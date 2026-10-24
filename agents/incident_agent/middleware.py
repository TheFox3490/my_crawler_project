"""
Citation check: a final answer may cite only URLs that a tool returned in this conversation.

When the model's final answer (no tool calls) cites another URL, the answer is sent back to the model once
with the list of those URLs, and the model writes the answer again. Only one retry per user turn, so a model
that insists cannot loop.
"""
from __future__ import annotations

import json
import re
from typing import Any

from langchain.agents.middleware import AgentState, after_model, hook_config
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from pipeline.common import canonical_url

URL_RE = re.compile(r"https?://[^\s)\]\"'<>`,]+")
CHECK_FLAG = "citation_check"


def _urls_in(value: Any) -> set[str]:
    """Every "url" value in a tool result (JSON of any nesting)."""
    found: set[str] = set()
    if isinstance(value, dict):
        for k, v in value.items():
            if k == "url" and isinstance(v, str):
                found.add(v)
            else:
                found |= _urls_in(v)
    elif isinstance(value, list):
        for v in value:
            found |= _urls_in(v)
    return found


def _text(message: Any) -> str:
    content = message.content
    if isinstance(content, list):
        return "\n".join(c.get("text", "") if isinstance(c, dict) else str(c) for c in content)
    return str(content or "")


def unseen_citations(messages: list) -> list[str]:
    """URLs cited in the last message that no tool returned in the conversation."""
    seen: set[str] = set()
    for m in messages:
        if isinstance(m, ToolMessage):
            try:
                seen |= {canonical_url(u) for u in _urls_in(json.loads(_text(m)))}
            except (json.JSONDecodeError, TypeError):
                continue
    cited = [u.rstrip(".,;:!?)]}*_") for u in URL_RE.findall(_text(messages[-1]))]
    return list(dict.fromkeys(u for u in cited if canonical_url(u) not in seen))


def _checked_this_turn(messages: list) -> bool:
    for m in reversed(messages):
        if isinstance(m, HumanMessage):
            if m.additional_kwargs.get(CHECK_FLAG):
                return True
            return False  # reached the user's own message
    return False


@after_model
@hook_config(can_jump_to=["model"])
def check_citations(state: AgentState, runtime: Any) -> dict[str, Any] | None:
    messages = state["messages"]
    last = messages[-1] if messages else None
    if not isinstance(last, AIMessage) or last.tool_calls or _checked_this_turn(messages):
        return None
    unseen = unseen_citations(messages)
    if not unseen:
        return None
    note = ("Your answer cites URLs that no tool returned in this conversation: " + ", ".join(unseen)
            + ". Remove them, or replace them with URLs from the search results, and give the final answer again.")
    return {"messages": [HumanMessage(content=note, additional_kwargs={CHECK_FLAG: True})], "jump_to": "model"}
