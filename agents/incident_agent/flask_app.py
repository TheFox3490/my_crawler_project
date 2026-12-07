"""
HTTP API of the incident agent.

    POST /api/chat                          one turn; returns the answer, the tool trace and the turn's artifact
    POST /api/chat/stream                   the same turn as Server-Sent Events (streaming.py)
    GET  /api/threads?user_id=              the user's conversations, newest first
    GET  /api/threads/<id>/messages         a conversation rebuilt from its checkpoint
    GET  /api/threads/<id>/artifacts        artifacts of a conversation, newest first
    GET  /api/artifacts/<id>                one artifact

    POST /api/login {username, password}    signs in (session cookie); POST /api/logout; GET /api/me

Everything except /api/health and /api/login requires a signed-in user (session cookie, or HTTP Basic for
scripts); users are added with `python -m agents.incident_agent.auth add-user <name>`. The user always comes
from the login, and a conversation can only be used by the user who started it.
Each user has daily limits on questions and rubles (spend.py); over a limit, a chat request gets 429.
Conversations (LangGraph checkpoints) and artifacts live in SQLite (AGENT_DB_PATH), so they survive restarts.
"""
from __future__ import annotations

import json
import logging
import os
import re
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from flask import Flask, Response, g, request, send_from_directory, session, stream_with_context
from langchain_core.messages import AIMessage, ToolMessage
from werkzeug.middleware.proxy_fix import ProxyFix

from . import artifacts, spend
from .agent import LLM_MODEL, build_agent, configure_logging, get_store
from .auth import LoginLimiter, get_user_db, login_required
from .schemas import IncidentAgentContext
from .streaming import stream_turn, tool_summary
from .tools import get_incident_document

THREAD_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")

logger = logging.getLogger("incident_agent.flask_app")


def _truncate(text: str, limit: int = 500) -> str:
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def tool_trace(turn: list) -> list[dict[str, Any]]:
    """Tool calls of a turn in call order, each with the one-line summary the stream shows and a result preview."""
    results = {m.tool_call_id: artifacts.message_text(m) for m in turn if isinstance(m, ToolMessage)}
    return [{"tool_call_id": c["id"], "name": c["name"], "input": c.get("args") or {},
             "status": "done" if c["id"] in results else "pending",
             "summary": tool_summary(c["name"], results[c["id"]]) if c["id"] in results else None,
             "result_preview": _truncate(results.get(c["id"], ""), 800)}
            for m in turn if isinstance(m, AIMessage) for c in (m.tool_calls or [])]


def _user_turns(messages: list) -> list[list]:
    """The conversation split into turns, each starting with a user message."""
    turns: list[list] = []
    for m in messages:
        if artifacts.is_user_message(m):
            turns.append([m])
        elif turns:
            turns[-1].append(m)
    return turns


def thread_messages(agent: Any, store: Any, user_id: str, thread_id: str) -> list[dict[str, Any]]:
    """A conversation as UI messages; answered turns carry their artifact preview."""
    snapshot = agent.get_state({"configurable": {"thread_id": thread_id}})
    messages = (getattr(snapshot, "values", None) or {}).get("messages", []) or []
    # one artifact per answered turn, in the same order
    saved = list(reversed(artifacts.list_artifacts(store, user_id, thread_id)))
    items: list[dict[str, Any]] = []
    for turn in _user_turns(messages):
        items.append({"id": uuid4().hex, "role": "user", "content": artifacts.message_text(turn[0])})
        final = next((m for m in reversed(turn[1:]) if isinstance(m, AIMessage) and not m.tool_calls), None)
        artifact = saved.pop(0) if final is not None and saved else None
        items.append({"id": uuid4().hex, "role": "assistant",
                      "content": artifacts.message_text(final) if final is not None else "",
                      "tools": tool_trace(turn[1:]),
                      "artifact": artifacts.preview(artifact) if artifact else None})
    return items


def create_app() -> Flask:
    configure_logging()
    secret = os.getenv("AGENT_SECRET_KEY")
    if not secret:
        raise RuntimeError("AGENT_SECRET_KEY is not set: it signs the login cookies (see README, 'Доступ')")
    agent = build_agent()
    store = get_store()
    users = get_user_db()
    limiter = LoginLimiter()

    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=secret,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        # behind HTTPS set AGENT_COOKIE_SECURE=true so the cookie is never sent over plain HTTP
        SESSION_COOKIE_SECURE=os.getenv("AGENT_COOKIE_SECURE", "false").lower() == "true",
        PERMANENT_SESSION_LIFETIME=timedelta(days=7),
    )
    if hops := int(os.getenv("AGENT_PROXY_HOPS", "0")):
        # behind a reverse proxy the client address comes from X-Forwarded-For (used by the login limiter)
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=hops, x_proto=hops, x_host=hops)

    def thread_id_from(payload: dict) -> str | None:
        thread_id = str(payload.get("thread_id") or uuid4().hex).strip()
        return thread_id if THREAD_ID_RE.fullmatch(thread_id) else None

    def owns(thread_id: str, *, create: bool = False) -> bool:
        """Whether the signed-in user may use the conversation; with create, an unused id becomes theirs."""
        owner = users.thread_owner(thread_id)
        if owner is not None:
            return owner == g.user
        if not create:
            return False
        # an unowned conversation that already has history (saved before logins existed) is not handed out
        snapshot = agent.get_state({"configurable": {"thread_id": thread_id}})
        if (getattr(snapshot, "values", None) or {}).get("messages"):
            return False
        return users.claim_thread(thread_id, g.user)

    @app.get("/api/health")
    def health():
        return {"ok": True}

    @app.post("/api/login")
    def login():
        client = request.remote_addr or "unknown"
        if limiter.blocked(client):
            return {"error": "too many failed logins, try again later"}, 429
        payload = request.get_json(silent=True) or {}
        username, password = str(payload.get("username") or ""), str(payload.get("password") or "")
        if not users.check(username, password):
            limiter.failed(client)
            logger.warning("login_failed | user=%r | client=%s", username[:64], client)
            return {"error": "wrong username or password"}, 401
        limiter.succeeded(client)
        session.clear()
        session["user"] = username
        session.permanent = True
        logger.info("login | user=%s | client=%s", username, client)
        return {"user": username}

    @app.post("/api/logout")
    def logout():
        session.clear()
        return {"ok": True}

    @app.get("/api/me")
    @login_required
    def me():
        return {"user": g.user, "limits": spend.limits_status(users, g.user)}

    @app.get("/api/sources/<uuid:point_id>")
    @login_required
    def source_document(point_id: UUID):
        hit = get_incident_document(str(point_id))
        if hit is None:
            return {"error": "source not found"}, 404
        payload = hit.payload
        return {
            "title": payload.get("title") or payload.get("name"),
            "company": payload.get("company"),
            "date": (payload.get("date") or "")[:10] or None,
            "url": payload.get("url"),
            "markdown": payload.get("markdown_content"),
        }

    def start_turn() -> tuple[str, str] | tuple[dict, int]:
        """(message, thread_id) of a chat request, or an error response; checks ownership and daily limits."""
        payload = request.get_json(silent=True) or {}
        message = str(payload.get("message", "")).strip()
        thread_id = thread_id_from(payload)
        if not message:
            return {"error": "message is required"}, 400
        if thread_id is None:
            return {"error": "thread_id: up to 64 letters, digits, '-' or '_'"}, 400
        if error := spend.limit_error(users, g.user):
            return {"error": error, **spend.limits_status(users, g.user)}, 429
        if not owns(thread_id, create=True):
            return {"error": "thread not found"}, 404
        return message, thread_id

    def charge(username: str, thread_id: str, usage: dict | None) -> None:
        """Count the turn against the user's daily limits (from the state when the turn failed midway)."""
        if usage is None:
            snapshot = agent.get_state({"configurable": {"thread_id": thread_id}})
            _, turn = artifacts.current_turn((getattr(snapshot, "values", None) or {}).get("messages", []) or [])
            usage = spend.turn_cost(turn)
        users.add_spend(username, usage["total_rub"])

    @app.post("/api/chat")
    @login_required
    def chat():
        started = start_turn()
        if isinstance(started[0], dict):
            return started
        message, thread_id = started
        user_id = g.user

        logger.info("api_chat_started | %s", json.dumps(
            {"user_id": user_id, "thread_id": thread_id, "message_preview": _truncate(message, 300)},
            ensure_ascii=False))
        try:
            result = agent.invoke(
                {"messages": [{"role": "user", "content": message}]},
                {"configurable": {"thread_id": thread_id}},
                context=IncidentAgentContext(user_id=user_id, thread_id=thread_id),
            )
        except Exception as e:  # provider errors, recursion limit: what was spent still counts
            logger.exception("api_chat_failed | thread_id=%s", thread_id)
            charge(user_id, thread_id, None)
            return {"error": f"{type(e).__name__}: {str(e)[:300]}"}, 502
        _, turn = artifacts.current_turn(result["messages"])
        artifact = artifacts.build_artifact(result["messages"], user_id=user_id, thread_id=thread_id, model=LLM_MODEL)
        if artifact:
            artifacts.save_artifact(store, artifact)
        charge(user_id, thread_id, artifact["usage"] if artifact else None)
        logger.info("api_chat_completed | %s", json.dumps(
            {"user_id": user_id, "thread_id": thread_id, "tool_calls": len(tool_trace(turn)),
             "artifact_id": artifact and artifact["artifact_id"],
             "cost_rub": artifact and artifact["usage"]["total_rub"]}, ensure_ascii=False))

        return {
            "user_id": user_id,
            "thread_id": thread_id,
            "assistant_message": artifact["answer"] if artifact else "",
            "tool_trace": tool_trace(turn),
            "artifact": artifacts.preview(artifact) if artifact else None,
            "usage": artifact["usage"] if artifact else None,
            "limits": spend.limits_status(users, user_id),
        }

    @app.post("/api/chat/stream")
    @login_required
    def chat_stream():
        """The same turn as /api/chat, as Server-Sent Events (see streaming.py for the event types)."""
        started = start_turn()
        if isinstance(started[0], dict):
            return started
        message, thread_id = started
        user_id = g.user

        def events():
            charged = False
            try:
                yield f"data: {json.dumps({'type': 'start', 'thread_id': thread_id}, ensure_ascii=False)}\n\n"
                for event in stream_turn(agent, store, message=message, user_id=user_id, thread_id=thread_id,
                                         model=LLM_MODEL):
                    if event["type"] in ("done", "error"):
                        charge(user_id, thread_id, event.get("usage") if event["type"] == "done" else None)
                        charged = True
                    if event["type"] == "done":
                        event["limits"] = spend.limits_status(users, user_id)
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
            finally:
                # the client went away mid-turn (waitress closes the generator): what was spent still counts
                if not charged:
                    logger.info("api_chat_stream_closed | thread_id=%s", thread_id)
                    charge(user_id, thread_id, None)

        return Response(stream_with_context(events()), mimetype="text/event-stream",
                        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/api/threads")
    @login_required
    def list_threads():
        threads: dict[str, dict[str, Any]] = {}
        for a in artifacts.list_artifacts(store, g.user, limit=1000):  # newest first
            t = threads.setdefault(a["thread_id"], {"thread_id": a["thread_id"], "updated_at_utc": a["created_at_utc"],
                                                    "turns": 0})
            t["turns"] += 1
            t["first_question"] = a["question"][:200]  # the oldest one wins: artifacts come newest first
        return {"items": list(threads.values())}

    @app.get("/api/threads/<thread_id>/messages")
    @login_required
    def list_thread_messages(thread_id: str):
        if not owns(thread_id):
            return {"error": "thread not found"}, 404
        return {"items": thread_messages(agent, store, g.user, thread_id)}

    @app.get("/api/threads/<thread_id>/artifacts")
    @login_required
    def list_thread_artifacts(thread_id: str):
        if not owns(thread_id):
            return {"error": "thread not found"}, 404
        return {"items": [artifacts.preview(a) for a in artifacts.list_artifacts(store, g.user, thread_id)]}

    @app.get("/api/artifacts/<artifact_id>")
    @login_required
    def get_artifact(artifact_id: str):
        artifact = artifacts.get_artifact(store, g.user, artifact_id)  # artifacts are stored per user
        if not artifact:
            return {"error": "artifact not found"}, 404
        return artifact

    frontend_dist = os.getenv("FRONTEND_DIST")
    if frontend_dist:
        dist_path = Path(frontend_dist).resolve()

        @app.route("/", defaults={"path": ""})
        @app.route("/<path:path>")
        def serve_frontend(path: str):
            """The web UI (frontend/dist): its files, and index.html for its routes (/c/<thread id>)."""
            if path == "api" or path.startswith("api/"):
                return {"error": "not found"}, 404
            if not (dist_path / "index.html").exists():
                return {"error": f"frontend build not found in {dist_path}"}, 500
            file_path = dist_path / path
            if path and file_path.is_file():
                # files under assets/ have a content hash in the name, so they never change
                return send_from_directory(dist_path, path,
                                           max_age=31536000 if path.startswith("assets/") else None)
            response = send_from_directory(dist_path, "index.html")
            response.headers["Cache-Control"] = "no-cache"  # a new build must reach the browser at once
            return response

    return app


if __name__ == "__main__":
    create_app().run(host="127.0.0.1", port=5000, debug=True)
