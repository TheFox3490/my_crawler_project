from __future__ import annotations

import difflib
import json
import logging
import re
import threading
from functools import lru_cache
from typing import Any

from langchain.messages import ToolMessage
from langchain.tools import ToolRuntime, tool
from langgraph.types import Command
from pydantic import BaseModel
from qdrant_client import models

from search.reranked_search import NO_MATCH_THRESHOLD, RerankedSearch

from .schemas import ReadIncidentInput, ResearchUpdateInput, SearchIncidentsInput

logger = logging.getLogger("incident_agent.tools")

SUMMARY_FIELDS = ("symptoms", "root_cause", "resolution", "lessons_learned")
PASSAGE_CHARS = 700
FIELD_CHARS = 700
# Qdrant local mode is not thread-safe, and the eval runs agents in threads
_QDRANT_LOCK = threading.Lock()


def _to_json_safe(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump()

    if isinstance(value, dict):
        return {k: _to_json_safe(v) for k, v in value.items()}

    if isinstance(value, list):
        return [_to_json_safe(v) for v in value]

    return value


def _truncate(text: str | None, limit: int) -> str:
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def _compact(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def get_report_namespace(user_id: str) -> tuple[str, ...]:
    return ("incident_agent", "reports", user_id)


def load_saved_report(store: Any, user_id: str, report_id: str) -> dict[str, Any] | None:
    """Reports saved by the former save_final_report tool (flask_app still shows them)."""
    item = store.get(get_report_namespace(user_id), report_id)
    if item is None:
        return None
    value = getattr(item, "value", None)
    if value is None:
        return None
    return _to_json_safe(value)


@lru_cache(maxsize=1)
def get_searcher() -> RerankedSearch:
    return RerankedSearch.from_env()


def get_search_api():
    return get_searcher().api


def _log_event(event: str, **payload: Any) -> None:
    try:
        logger.info("%s | %s", event, json.dumps(_to_json_safe(payload), ensure_ascii=False, default=str))
    except Exception:
        logger.info("%s | %r", event, payload)


@lru_cache(maxsize=1)
def _companies() -> dict[str, str]:
    """lower-case company name -> the canonical name stored in the index."""
    api = get_search_api()
    names: dict[str, str] = {}
    offset = None
    with _QDRANT_LOCK:
        while True:
            points, offset = api.qdrant_client.scroll(api.collection_name, limit=256, offset=offset,
                                                      with_payload=["company"], with_vectors=False)
            for p in points:
                if (p.payload or {}).get("company"):
                    names[p.payload["company"].lower()] = p.payload["company"]
            if offset is None:
                return names


@lru_cache(maxsize=256)
def _doc_chunks(point_id: str) -> tuple[dict, ...]:
    """All passage chunks of a document, in reading order."""
    searcher = get_searcher()
    with _QDRANT_LOCK:
        points, _ = searcher.api.qdrant_client.scroll(
            searcher.hybrid.chunk_collection, limit=1000, with_payload=True, with_vectors=False,
            scroll_filter=models.Filter(must=[models.FieldCondition(key="doc_point_id",
                                                                    match=models.MatchValue(value=point_id))]))
    chunks = [p.payload for p in points]
    return tuple(sorted(chunks, key=lambda c: c.get("chunk_index", 0)))


def _section(heading_path: list[str] | None) -> str:
    return " > ".join(heading_path or []) or "(no heading)"


def _section_list(chunks: tuple[dict, ...]) -> list[dict[str, Any]]:
    """Consecutive chunks of the same section collapsed into one entry: {"chunks": "3-7", "section": ...}."""
    out: list[dict[str, Any]] = []
    for c in chunks:
        section, i = _section(c.get("heading_path")), c.get("chunk_index", 0)
        if out and out[-1]["section"] == section:
            out[-1]["last"] = i
        else:
            out.append({"first": i, "last": i, "section": section})
    return [{"chunks": str(e["first"]) if e["first"] == e["last"] else f"{e['first']}-{e['last']}",
             "section": e["section"]} for e in out]


def _normalize_query(query: str | None, company: str | None) -> str:
    return re.sub(r"\W+", " ", f"{query or ''} {company or ''}".lower()).strip()


def _previous_searches(runtime: ToolRuntime) -> list[str]:
    """Normalized (query, company) of this run's earlier search_incidents calls."""
    state = getattr(runtime, "state", None) or {}
    seen = []
    for message in state.get("messages", []) if hasattr(state, "get") else []:
        for call in getattr(message, "tool_calls", None) or []:
            if call.get("name") == "search_incidents" and call.get("id") != runtime.tool_call_id:
                args = call.get("args") or {}
                seen.append(_normalize_query(args.get("query"), args.get("company")))
    return seen


def _hit_brief(hit) -> dict[str, Any]:
    p = hit.payload
    chunk = p.get("best_chunk") or {}
    return {
        "point_id": hit.point_id,
        "url": p.get("url"),
        "title": p.get("title") or p.get("name"),
        "company": p.get("company"),
        "date": (p.get("date") or "")[:10] or None,
        "summary": _truncate(p.get("short_description"), 300),
        "match": p.get("match"),
        "score": round(hit.score or 0.0, 2),
        "passage": {"chunk": chunk.get("chunk_index"), "section": _section(chunk.get("heading_path")),
                    "text": _truncate(chunk.get("text"), PASSAGE_CHARS)} if chunk else None,
    }


@tool(args_schema=ResearchUpdateInput)
def research_update(hypothesis: str, matches: str, gaps: str, next_step: str) -> str:
    """
    Checkpoint: write down your current hypothesis and check it against the question before you continue or
    answer. List what the retrieved text confirms and, honestly, what it does not. The user sees these notes.
    """
    _log_event("research_update", hypothesis=hypothesis, matches=matches, gaps=gaps, next_step=next_step)
    return "Checkpoint recorded."


@tool(args_schema=SearchIncidentsInput)
def search_incidents(query: str, company: str | None = None, runtime: ToolRuntime | None = None) -> Command:
    """
    Search the postmortem database. Returns the 5 best incidents, each with its best matching passage and a
    match label from a reranker: "strong" (very likely relevant), "possible", "weak" (probably unrelated).
    """
    if runtime is None:
        raise RuntimeError("search_incidents expected ToolRuntime but did not receive it.")

    def reply(payload: dict[str, Any], **state: Any) -> Command:
        return Command(update={"messages": [ToolMessage(content=_compact(payload), tool_call_id=runtime.tool_call_id)],
                               **state})

    query = (query or "").strip()
    if not query:
        return reply({"error": "query must not be empty"})

    company_name = None
    if company and company.strip():
        company_name = _companies().get(company.strip().lower())
        if company_name is None:
            close = difflib.get_close_matches(company.strip(), list(_companies().values()), n=5, cutoff=0.6)
            return reply({"error": f"no incidents of company {company!r} in the database",
                          "similar_company_names": close})

    if _normalize_query(query, company_name) in _previous_searches(runtime):
        return reply({"error": "this exact search was already run in this conversation; its results are above. "
                               "Reword the query (other symptoms, components, likely cause) or read a result."})

    searcher = get_searcher()
    filters = [searcher.api.keyword_filter("company", [company_name])] if company_name else None
    _log_event("tool_called", tool_name="search_incidents", tool_call_id=runtime.tool_call_id,
               query=query, company=company_name)
    with _QDRANT_LOCK:
        candidates = searcher.hybrid.candidates(query_text=query, per_list=searcher.per_list, keyword_filters=filters)
    hits = searcher.rerank_candidates(query, candidates)

    results = [_hit_brief(h) for h in hits]
    payload: dict[str, Any] = {"query": query, "company": company_name, "results": results}
    if not hits or (hits[0].score or 0.0) < NO_MATCH_THRESHOLD:
        payload["note"] = ("No strong match. The database may not contain this incident. Try one or two "
                           "differently worded queries before concluding that there is no match.")
    _log_event("tool_result", tool_name="search_incidents", tool_call_id=runtime.tool_call_id,
               point_ids=[r["point_id"] for r in results], scores=[r["score"] for r in results])
    return reply(payload, last_search_query=query, last_shortlist=results)


@tool(args_schema=ReadIncidentInput)
def read_incident(point_id: str, chunks: list[int] | None = None) -> str:
    """
    Read an incident document: its summary, the list of its sections (by chunk number) and, if requested,
    the full text of up to 4 chunks. Use it to verify the specific details of the question in the text itself.
    """
    api = get_search_api()
    _log_event("tool_called", tool_name="read_incident", point_id=point_id, chunks=chunks)
    with _QDRANT_LOCK:
        hit = api.get_by_point_id(point_id) if point_id and point_id.strip() else None
    if hit is None:
        return _compact({"error": "document not found", "point_id": point_id})

    p = hit.payload
    doc_chunks = _doc_chunks(hit.point_id)
    by_index = {c.get("chunk_index"): c for c in doc_chunks}
    wanted = list(dict.fromkeys(chunks or []))[:4]
    payload: dict[str, Any] = {
        "point_id": hit.point_id,
        "url": p.get("url"),
        "title": p.get("title") or p.get("name"),
        "company": p.get("company"),
        "date": (p.get("date") or "")[:10] or None,
        "summary": _truncate(p.get("short_description"), FIELD_CHARS),
        **{k: _truncate(p.get(k), FIELD_CHARS) for k in SUMMARY_FIELDS if p.get(k)},
        "sections": _section_list(doc_chunks),
        "chunks": [{"chunk": i, "section": _section(by_index[i].get("heading_path")), "text": by_index[i].get("text")}
                   for i in wanted if i in by_index],
    }
    missing = [i for i in wanted if i not in by_index]
    if missing:
        payload["missing_chunks"] = missing
    _log_event("tool_result", tool_name="read_incident", point_id=hit.point_id, chunks=wanted,
               total_chunks=len(doc_chunks))
    return _compact(payload)
