"""
HTTP API of the incident agent.

    POST /api/chat                          one turn; returns the answer, the tool trace and the turn's artifact
    POST /api/chat/stream                   the same turn as Server-Sent Events (streaming.py)
    GET  /api/threads?user_id=              the user's conversations, newest first
    GET  /api/threads/<id>/messages         a conversation rebuilt from its checkpoint
    GET  /api/threads/<id>/artifacts        artifacts of a conversation, newest first
    GET  /api/artifacts/<id>                one artifact

Conversations (LangGraph checkpoints) and artifacts live in SQLite (AGENT_DB_PATH), so they survive restarts.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any
from uuid import uuid4

from flask import Flask, Response, request, send_from_directory, stream_with_context
from langchain_core.messages import AIMessage, ToolMessage

from . import artifacts
from .agent import LLM_MODEL, build_agent, configure_logging, get_store
from .schemas import IncidentAgentContext
from .streaming import stream_turn

logger = logging.getLogger("incident_agent.flask_app")


def _truncate(text: str, limit: int = 500) -> str:
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def tool_trace(turn: list) -> list[dict[str, Any]]:
    """Tool calls of a turn in call order, each with a preview of its result."""
    results = {m.tool_call_id: artifacts.message_text(m) for m in turn if isinstance(m, ToolMessage)}
    return [{"tool_call_id": c["id"], "name": c["name"], "input": c.get("args") or {},
             "status": "done" if c["id"] in results else "pending",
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
    agent = build_agent()
    store = get_store()

    app = Flask(__name__)

    def user_id_arg() -> str:
        return str(request.args.get("user_id") or "local_user").strip()

    @app.get("/api/health")
    def health():
        return {"ok": True}

    @app.post("/api/chat")
    def chat():
        payload = request.get_json(silent=True) or {}
        message = str(payload.get("message", "")).strip()
        user_id = str(payload.get("user_id") or "local_user").strip()
        thread_id = str(payload.get("thread_id") or uuid4().hex).strip()
        if not message:
            return {"error": "message is required"}, 400

        logger.info("api_chat_started | %s", json.dumps(
            {"user_id": user_id, "thread_id": thread_id, "message_preview": _truncate(message, 300)},
            ensure_ascii=False))
        result = agent.invoke(
            {"messages": [{"role": "user", "content": message}]},
            {"configurable": {"thread_id": thread_id}},
            context=IncidentAgentContext(user_id=user_id, thread_id=thread_id),
        )
        _, turn = artifacts.current_turn(result["messages"])
        artifact = artifacts.build_artifact(result["messages"], user_id=user_id, thread_id=thread_id, model=LLM_MODEL)
        if artifact:
            artifacts.save_artifact(store, artifact)
        logger.info("api_chat_completed | %s", json.dumps(
            {"user_id": user_id, "thread_id": thread_id, "tool_calls": len(tool_trace(turn)),
             "artifact_id": artifact and artifact["artifact_id"]}, ensure_ascii=False))

        return {
            "user_id": user_id,
            "thread_id": thread_id,
            "assistant_message": artifact["answer"] if artifact else "",
            "tool_trace": tool_trace(turn),
            "artifact": artifacts.preview(artifact) if artifact else None,
        }

    @app.post("/api/chat/stream")
    def chat_stream():
        """The same turn as /api/chat, as Server-Sent Events (see streaming.py for the event types)."""
        payload = request.get_json(silent=True) or {}
        message = str(payload.get("message", "")).strip()
        user_id = str(payload.get("user_id") or "local_user").strip()
        thread_id = str(payload.get("thread_id") or uuid4().hex).strip()
        if not message:
            return {"error": "message is required"}, 400

        def events():
            yield f"data: {json.dumps({'type': 'start', 'thread_id': thread_id}, ensure_ascii=False)}\n\n"
            for event in stream_turn(agent, store, message=message, user_id=user_id, thread_id=thread_id,
                                     model=LLM_MODEL):
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

        return Response(stream_with_context(events()), mimetype="text/event-stream",
                        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/api/threads")
    def list_threads():
        threads: dict[str, dict[str, Any]] = {}
        for a in artifacts.list_artifacts(store, user_id_arg(), limit=1000):  # newest first
            t = threads.setdefault(a["thread_id"], {"thread_id": a["thread_id"], "updated_at_utc": a["created_at_utc"],
                                                    "turns": 0})
            t["turns"] += 1
            t["first_question"] = a["question"][:200]  # the oldest one wins: artifacts come newest first
        return {"items": list(threads.values())}

    @app.get("/api/threads/<thread_id>/messages")
    def list_thread_messages(thread_id: str):
        return {"items": thread_messages(agent, store, user_id_arg(), thread_id)}

    @app.get("/api/threads/<thread_id>/artifacts")
    def list_thread_artifacts(thread_id: str):
        return {"items": [artifacts.preview(a) for a in artifacts.list_artifacts(store, user_id_arg(), thread_id)]}

    @app.get("/api/artifacts/<artifact_id>")
    def get_artifact(artifact_id: str):
        artifact = artifacts.get_artifact(store, user_id_arg(), artifact_id)
        if not artifact:
            return {"error": "artifact not found"}, 404
        return artifact

    frontend_dist = os.getenv("FRONTEND_DIST")
    if frontend_dist:
        dist_path = Path(frontend_dist).resolve()

        @app.route("/", defaults={"path": ""})
        @app.route("/<path:path>")
        def serve_frontend(path: str):
            if not dist_path.exists():
                return {"error": f"FRONTEND_DIST does not exist: {dist_path}"}, 500

            file_path = dist_path / path
            if path and file_path.exists() and file_path.is_file():
                return send_from_directory(dist_path, path)

            index_path = dist_path / "index.html"
            if index_path.exists():
                return send_from_directory(dist_path, "index.html")

            return {"error": "frontend build not found"}, 404

    return app


if __name__ == "__main__":
    create_app().run(host="127.0.0.1", port=5000, debug=True)
