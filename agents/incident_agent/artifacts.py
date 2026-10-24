"""
Artifacts: a record of every answered turn, built by the service from the turn's messages, without the LLM.

The model never writes or reads artifacts; its earlier answers are already in the conversation history.
An artifact keeps what a reader of the answer needs next to it:
  - the answer text as the model wrote it
  - sources: the incidents the answer cites, with title / company / date taken from the tool results
    (the citation check guarantees that every cited URL came from a tool)
  - seen / read: what the agent found and opened while answering, for "why this answer"
  - usage: tokens and the billed cost of the turn's model calls
Stored in the LangGraph store under ("incident_agent", "artifacts", user_id), keyed by artifact id.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from pipeline.common import canonical_url

from .middleware import CHECK_FLAG, URL_RE

ARTIFACT_NAMESPACE = ("incident_agent", "artifacts")


def namespace(user_id: str) -> tuple[str, ...]:
    return (*ARTIFACT_NAMESPACE, user_id)


def message_text(message: Any) -> str:
    content = message.content
    if isinstance(content, list):
        return "\n".join(c.get("text", "") if isinstance(c, dict) else str(c) for c in content)
    return str(content or "")


def is_user_message(message: Any) -> bool:
    """A message the user wrote (the citation check's correction note is a HumanMessage too)."""
    return isinstance(message, HumanMessage) and not message.additional_kwargs.get(CHECK_FLAG)


def current_turn(messages: list) -> tuple[str, list]:
    """(the user's latest message, everything after it)."""
    for i in range(len(messages) - 1, -1, -1):
        if is_user_message(messages[i]):
            return message_text(messages[i]), messages[i + 1:]
    return "", messages


def _tool_payloads(turn: list) -> list[tuple[str, dict]]:
    """(tool name, parsed JSON result) for every tool result of the turn."""
    names = {c["id"]: c["name"] for m in turn if isinstance(m, AIMessage) for c in (m.tool_calls or [])}
    out = []
    for m in turn:
        if isinstance(m, ToolMessage):
            try:
                payload = json.loads(message_text(m))
            except (json.JSONDecodeError, TypeError):
                continue
            if isinstance(payload, dict):
                out.append((names.get(m.tool_call_id, m.name or "tool"), payload))
    return out


def _doc_ref(d: dict) -> dict[str, Any]:
    return {k: d.get(k) for k in ("point_id", "url", "title", "company", "date")}


def build_artifact(messages: list, *, user_id: str, thread_id: str, model: str) -> dict[str, Any] | None:
    """The artifact of the conversation's last turn, or None if the turn has no final answer."""
    question, turn = current_turn(messages)
    final = next((m for m in reversed(turn) if isinstance(m, AIMessage) and not m.tool_calls
                  and message_text(m).strip()), None)
    if final is None:
        return None
    answer = message_text(final).strip()

    def collect(msgs: list) -> tuple[dict[str, dict], dict[str, dict]]:
        """canonical url -> document reference, for search results and for documents read, in tool order."""
        seen: dict[str, dict] = {}
        read: dict[str, dict] = {}
        for name, payload in _tool_payloads(msgs):
            if name == "search_incidents":
                for r in payload.get("results") or []:
                    if r.get("url"):
                        seen.setdefault(canonical_url(r["url"]), {**_doc_ref(r), "match": r.get("match"),
                                                                 "score": r.get("score")})
            elif name == "read_incident" and payload.get("url"):
                ref = _doc_ref(payload)
                read.setdefault(canonical_url(payload["url"]), ref)
                seen.setdefault(canonical_url(payload["url"]), ref)
        return seen, read

    seen, read = collect(turn)
    # a follow-up answer may cite a document found in an earlier turn of the conversation
    known, _ = collect(messages)
    cited = dict.fromkeys(canonical_url(u.rstrip(".,;:!?)]}*_")) for u in URL_RE.findall(answer))
    sources = [seen.get(u) or known[u] for u in cited if u in seen or u in known]

    usage = {"input_tokens": 0, "output_tokens": 0, "billed_rub": 0.0}
    for m in turn:
        if isinstance(m, AIMessage):
            u = m.usage_metadata or {}
            usage["input_tokens"] += u.get("input_tokens", 0)
            usage["output_tokens"] += u.get("output_tokens", 0)
            usage["billed_rub"] += float(((m.response_metadata or {}).get("token_usage") or {}).get("cost") or 0.0)

    return {
        "artifact_id": f"art_{uuid4().hex[:12]}",
        "user_id": user_id,
        "thread_id": thread_id,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "model": model,
        "question": question,
        "answer": answer,
        "sources": sources,
        "seen": list(seen.values()),
        "read": list(read.values()),
        "tool_calls": [c["name"] for m in turn if isinstance(m, AIMessage) for c in (m.tool_calls or [])],
        "usage": usage,
    }


def save_artifact(store: Any, artifact: dict[str, Any]) -> None:
    store.put(namespace(artifact["user_id"]), artifact["artifact_id"], artifact)


def get_artifact(store: Any, user_id: str, artifact_id: str) -> dict[str, Any] | None:
    item = store.get(namespace(user_id), artifact_id)
    return item.value if item is not None else None


def list_artifacts(store: Any, user_id: str, thread_id: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
    """Newest first."""
    items = store.search(namespace(user_id), filter={"thread_id": thread_id} if thread_id else None, limit=limit)
    return sorted((i.value for i in items), key=lambda a: a["created_at_utc"], reverse=True)


def preview(artifact: dict[str, Any]) -> dict[str, Any]:
    """What a thread view shows for an artifact."""
    return {
        "artifact_id": artifact["artifact_id"],
        "thread_id": artifact["thread_id"],
        "created_at_utc": artifact["created_at_utc"],
        "question": artifact["question"][:200],
        "sources": [{"title": s.get("title"), "company": s.get("company"), "url": s.get("url")}
                    for s in artifact["sources"]],
    }
