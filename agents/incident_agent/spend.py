"""
What a turn cost and the per-user daily limits.

A turn's cost has two parts:
  - model calls: the provider returns the billed cost in every response (token_usage.cost; when streaming,
    chat_model.py keeps it from the last chunk), so any model in OPENAI_MODEL is counted exactly; if a
    response has no cost, its tokens are priced with the /models list times LIST_PRICE_MARKUP (an estimate)
  - the reranker's /models price matched the balance exactly (2026-10-24), so it needs no markup
  - reranker calls: the /rerank response has only a token count; search_incidents puts it in
    ToolMessage.artifact, and it is priced with the provider's /models list (fetched and cached here),
    so a different reranker model is priced automatically too
Query embeddings (~30 tokens, fractions of a kopeck) are not counted.

Limits per user and UTC day: AGENT_DAILY_LIMIT_RUB (default 30) and AGENT_DAILY_QUESTIONS (default 30).
The check runs before a turn, and a turn's cost is only known after it, so the last turn of the day can go
over the rubles limit by at most one turn (bounded by the tool budgets, ~2-3 RUB).
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import urllib.request
from typing import Any

from langchain_core.messages import AIMessage, ToolMessage

logger = logging.getLogger("incident_agent.spend")

DAILY_LIMIT_RUB = float(os.getenv("AGENT_DAILY_LIMIT_RUB", "30"))
DAILY_QUESTIONS = int(os.getenv("AGENT_DAILY_QUESTIONS", "30"))
PRICES_TTL = 6 * 3600
# routerai bills model calls above the /models list price: 0.141 billed vs 0.090 listed for one DeepSeek V4.1
# turn (2026-10-24). Only used when a response has no cost, so that estimate errs high rather than low.
LIST_PRICE_MARKUP = 1.6


class PriceList:
    """(prompt, completion) price per token of every model at the provider (RUB), from GET {OPENAI_BASE_URL}/models."""

    def __init__(self) -> None:
        self._prices: dict[str, tuple[float, float]] = {}
        self._fetched = 0.0
        self._lock = threading.Lock()
        self._warned: set[str] = set()

    def _refresh(self) -> None:
        base = os.environ["OPENAI_BASE_URL"].rstrip("/")
        req = urllib.request.Request(base + "/models", headers={"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"]})
        data = json.load(urllib.request.urlopen(req, timeout=30))
        self._prices = {m["id"]: (float((m.get("pricing") or {}).get("prompt") or 0),
                                  float((m.get("pricing") or {}).get("completion") or 0))
                        for m in data.get("data", [])}
        self._fetched = time.time()

    def prices(self, model: str, warn: bool = True) -> tuple[float, float] | None:
        with self._lock:
            if time.time() - self._fetched > PRICES_TTL:
                try:
                    self._refresh()
                except Exception:  # keep the old prices; a failed refresh is retried on the next turn
                    logger.exception("price_list_refresh_failed")
            price = self._prices.get(model)
        if price is None and warn and model not in self._warned:
            self._warned.add(model)
            logger.warning("no price for %s at the provider: its calls are not counted in spend", model)
        return price


PRICES = PriceList()


def model_call_cost(message: AIMessage) -> float:
    """The billed cost of one model response; tokens x list price when the provider sent no cost."""
    cost = ((message.response_metadata or {}).get("token_usage") or {}).get("cost")
    if cost is not None:
        return float(cost)
    usage = message.usage_metadata or {}
    if not usage:
        return 0.0
    # the provider may report the model name without its "vendor/" prefix
    prices = PRICES.prices((message.response_metadata or {}).get("model_name") or "", warn=False) \
        or PRICES.prices(os.getenv("OPENAI_MODEL", ""))
    if not prices:
        return 0.0
    list_cost = usage.get("input_tokens", 0) * prices[0] + usage.get("output_tokens", 0) * prices[1]
    return list_cost * LIST_PRICE_MARKUP


def turn_cost(turn: list) -> dict[str, Any]:
    """{"model_rub", "search_rub", "total_rub"} of the turn's messages (everything after the user's message)."""
    model_rub = sum(model_call_cost(m) for m in turn if isinstance(m, AIMessage))
    search_rub = 0.0
    for m in turn:
        if isinstance(m, ToolMessage) and isinstance(m.artifact, dict):
            for paid in m.artifact.get("paid") or []:
                prices = PRICES.prices(paid["model"])
                search_rub += (prices[0] if prices else 0.0) * paid.get("tokens", 0)
    return {"model_rub": round(model_rub, 4), "search_rub": round(search_rub, 4),
            "total_rub": round(model_rub + search_rub, 4)}


def limit_error(user_db: Any, username: str) -> str | None:
    """Why the user may not start another turn today, or None."""
    rub, questions = user_db.spent_today(username)
    if questions >= DAILY_QUESTIONS:
        return f"daily limit of {DAILY_QUESTIONS} questions reached"
    if rub >= DAILY_LIMIT_RUB:
        return f"daily spending limit of {DAILY_LIMIT_RUB:g} RUB reached"
    return None


def limits_status(user_db: Any, username: str) -> dict[str, Any]:
    rub, questions = user_db.spent_today(username)
    return {"spent_rub_today": round(rub, 2), "limit_rub": DAILY_LIMIT_RUB,
            "questions_today": questions, "limit_questions": DAILY_QUESTIONS}
