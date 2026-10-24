"""
A turn of the agent as a stream of UI events (flask_app serves them as Server-Sent Events).

    {"type": "reasoning", "text": ...}            a piece of the model's reasoning
    {"type": "token", "text": ...}                a piece of the answer text
    {"type": "tool_start", "id", "name", "input"} the model called a tool
    {"type": "tool_end", "id", "name", "summary"} the tool returned; summary is a one-line description
    {"type": "retry", "reason": ...}              the answer shown so far is discarded (the citation check sent
                                                  it back to the model), a new one follows
    {"type": "done", "answer", "artifact", "usage"}  the turn is over; the artifact is saved
    {"type": "error", "message": ...}
"""
from __future__ import annotations

import json
import logging
import time
from typing import Any, Iterator

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from . import artifacts
from .middleware import CHECK_FLAG
from .schemas import IncidentAgentContext

logger = logging.getLogger("incident_agent.streaming")


def tool_summary(name: str, content: str) -> str:
    try:
        payload = json.loads(content)
    except (json.JSONDecodeError, TypeError):
        return content[:200]
    if not isinstance(payload, dict):
        return content[:200]
    if payload.get("error"):
        return f"error: {payload['error']}"
    if name == "search_incidents":
        results = payload.get("results") or []
        if not results:
            return "nothing found"
        best = results[0]
        return f"{len(results)} results, best: {best.get('company')}: {best.get('title')} ({best.get('match')})"
    if name == "read_incident":
        return f"read {payload.get('company')}: {payload.get('title')}" + (
            f", chunks {[c['chunk'] for c in payload.get('chunks') or []]}" if payload.get("chunks") else "")
    return content[:200]


def stream_turn(agent: Any, store: Any, *, message: str, user_id: str, thread_id: str, model: str) -> Iterator[dict]:
    names: dict[str, str] = {}
    last_token = time.monotonic()
    try:
        for mode, data in agent.stream(
            {"messages": [{"role": "user", "content": message}]},
            {"configurable": {"thread_id": thread_id}},
            context=IncidentAgentContext(user_id=user_id, thread_id=thread_id),
            stream_mode=["messages", "updates"],
        ):
            if mode == "messages":
                chunk, meta = data
                if meta.get("langgraph_node") != "model" or isinstance(chunk, ToolMessage):
                    continue
                if reasoning := (chunk.additional_kwargs or {}).get("reasoning_content"):
                    yield {"type": "reasoning", "text": reasoning}
                if text := artifacts.message_text(chunk):
                    last_token = time.monotonic()
                    yield {"type": "token", "text": text}
                continue
            for node, update in data.items():
                for m in (update or {}).get("messages", []) if isinstance(update, dict) else []:
                    if isinstance(m, AIMessage):
                        for call in m.tool_calls or []:
                            names[call["id"]] = call["name"]
                            yield {"type": "tool_start", "id": call["id"], "name": call["name"],
                                   "input": call.get("args") or {}}
                    elif isinstance(m, ToolMessage):
                        name = names.get(m.tool_call_id, m.name or "tool")
                        yield {"type": "tool_end", "id": m.tool_call_id, "name": name,
                               "summary": tool_summary(name, artifacts.message_text(m))}
                    elif isinstance(m, HumanMessage) and m.additional_kwargs.get(CHECK_FLAG):
                        yield {"type": "retry", "reason": "the answer cited a URL no tool returned"}
    except Exception as e:  # provider errors, recursion limit
        logger.exception("stream_turn_failed | thread_id=%s", thread_id)
        yield {"type": "error", "message": f"{type(e).__name__}: {str(e)[:300]}"}
        return

    graph_done = time.monotonic()
    snapshot = agent.get_state({"configurable": {"thread_id": thread_id}})
    messages = (getattr(snapshot, "values", None) or {}).get("messages", []) or []
    artifact = artifacts.build_artifact(messages, user_id=user_id, thread_id=thread_id, model=model)
    if artifact:
        artifacts.save_artifact(store, artifact)
    logger.info("stream_turn_timing | thread_id=%s | last_token_to_graph_end=%.1fs | artifact=%.1fs", thread_id,
                graph_done - last_token, time.monotonic() - graph_done)
    yield {"type": "done", "answer": artifact["answer"] if artifact else "",
           "artifact": artifacts.preview(artifact) if artifact else None,
           "usage": artifact["usage"] if artifact else None}
