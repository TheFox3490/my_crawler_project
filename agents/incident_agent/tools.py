from __future__ import annotations

import json
import logging
from functools import lru_cache
from typing import Any
from pydantic import BaseModel

from langchain.tools import tool

from search.qdrant_search_api import QdrantSearchAPI

from .schemas import (
    GetIncidentDetailsInput,
    SearchIncidentsInput,
    SubmitFinalAnswerInput,
)

logger = logging.getLogger("incident_agent.tools")


def _to_json_safe(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump()

    if isinstance(value, dict):
        return {k: _to_json_safe(v) for k, v in value.items()}

    if isinstance(value, list):
        return [_to_json_safe(v) for v in value]

    return value


@lru_cache(maxsize=1)
def get_search_api() -> QdrantSearchAPI:
    return QdrantSearchAPI.from_env(debug=False)


def _log_event(event: str, **payload: Any) -> None:
    try:
        logger.info("%s | %s", event, json.dumps(payload, ensure_ascii=False, default=str))
    except Exception:
        logger.info("%s | %r", event, payload)


@tool
def think(thought: str) -> str:
    """
    Record a short planning note or search hypothesis for debugging.
    Do not use for long chain-of-thought dumps.
    Keep it concise and action-oriented.
    """
    cleaned = (thought or "").strip()
    _log_event("think", thought=cleaned)
    return "Thought recorded. Proceed to the next action."


@tool(args_schema=SearchIncidentsInput)
def search_incidents(
    query_text: str | None = None,
    document_kinds: list[str] | None = None,
    incident_categories: list[str] | None = None,
    infrastructure: list[str] | None = None,
    company: str | None = None,
    tech_stack_text: str | None = None,
    key_terms_text: str | None = None,
    limit: int = 5,
) -> str:
    """
    Search incident documents using semantic query, enum filters, and optional text refinements.
    Prefer broad semantic search first, then add filters cautiously.
    """
    api = get_search_api()

    keyword_filters = []
    text_filters = []

    if document_kinds:
        keyword_filters.append(api.keyword_filter("document_kind", document_kinds))
    if incident_categories:
        keyword_filters.append(api.keyword_filter("incident_categories", incident_categories))
    if infrastructure:
        keyword_filters.append(api.keyword_filter("infrastructure", infrastructure))
    if company and company.strip():
        keyword_filters.append(api.keyword_filter("company", [company.strip()]))

    if tech_stack_text and tech_stack_text.strip():
        text_filters.append(api.text_filter("tech_stack_text", tech_stack_text, any_mode=False))
    if key_terms_text and key_terms_text.strip():
        text_filters.append(api.text_filter("key_terms_text", key_terms_text, any_mode=False))

    _log_event(
        "tool_called",
        tool_name="search_incidents",
        query_text=query_text,
        document_kinds=document_kinds or [],
        incident_categories=incident_categories or [],
        infrastructure=infrastructure or [],
        company=company,
        tech_stack_text=tech_stack_text,
        key_terms_text=key_terms_text,
        limit=limit,
    )

    result = api.search(
        query_text=query_text,
        limit=limit,
        keyword_filters=keyword_filters or None,
        text_filters=text_filters or None,
    )

    brief_hits = [api.hit_to_brief_dict(hit) for hit in result.hits]

    payload = {
        "mode": result.mode,
        "query_text": result.query_text,
        "filter_applied": result.filter_applied,
        "hit_count": len(result.hits),
        "hits": brief_hits,
    }

    _log_event(
        "tool_result",
        tool_name="search_incidents",
        mode=result.mode,
        hit_count=len(result.hits),
        point_ids=[hit["point_id"] for hit in brief_hits],
    )

    return json.dumps(payload, ensure_ascii=False, indent=2)


@tool(args_schema=GetIncidentDetailsInput)
def get_incident_details(
    point_id: str | None = None,
    url: str | None = None,
    include_markdown: bool = False,
    markdown_char_limit: int = 4000,
) -> str:
    """
    Retrieve detailed information for a specific incident document by point_id or URL.
    Prefer point_id when available.
    """
    api = get_search_api()

    _log_event(
        "tool_called",
        tool_name="get_incident_details",
        point_id=point_id,
        url=url,
        include_markdown=include_markdown,
        markdown_char_limit=markdown_char_limit,
    )

    hit = None
    if point_id and str(point_id).strip():
        hit = api.get_by_point_id(point_id)
    elif url and str(url).strip():
        hit = api.get_by_url(url)

    if hit is None:
        payload = {
            "found": False,
            "error": "Document not found.",
            "point_id": point_id,
            "url": url,
        }
        _log_event("tool_result", tool_name="get_incident_details", found=False)
        return json.dumps(payload, ensure_ascii=False, indent=2)

    p = hit.payload
    markdown_content = p.get("markdown_content")
    markdown_out = None
    markdown_truncated = False

    if include_markdown and isinstance(markdown_content, str):
        markdown_out = markdown_content[:markdown_char_limit]
        markdown_truncated = len(markdown_content) > len(markdown_out)

    payload = {
        "found": True,
        "point_id": hit.point_id,
        "url": p.get("url"),
        "name": p.get("name"),
        "description": p.get("description"),
        "company": p.get("company"),
        "date": p.get("date"),
        "document_kind": p.get("document_kind"),
        "short_description": p.get("short_description"),
        "incident_categories": p.get("incident_categories", []),
        "tech_stack": p.get("tech_stack", []),
        "infrastructure": p.get("infrastructure", []),
        "key_terms": p.get("key_terms", []),
        "symptoms": p.get("symptoms"),
        "root_cause": p.get("root_cause"),
        "resolution": p.get("resolution"),
        "lessons_learned": p.get("lessons_learned"),
        "stage6_confidence": p.get("stage6_confidence"),
        "markdown_included": include_markdown,
        "markdown_truncated": markdown_truncated,
        "markdown_content": markdown_out,
    }

    _log_event(
        "tool_result",
        tool_name="get_incident_details",
        found=True,
        point_id=hit.point_id,
        url=p.get("url"),
    )

    return json.dumps(payload, ensure_ascii=False, indent=2)


@tool(args_schema=SubmitFinalAnswerInput)
def submit_final_answer(
    summary: str,
    likely_patterns: list[str] | None = None,
    similar_incidents: list[Any] | None = None,
    recommended_checks: list[str] | None = None,
    possible_mitigations: list[str] | None = None,
    caveats: list[str] | None = None,
    references: list[str] | None = None,
) -> str:
    """
    Submit a structured final report when a structured answer is more useful than a plain chat reply.
    This tool is optional, not mandatory for every turn.
    """
    payload = {
        "summary": summary,
        "likely_patterns": likely_patterns or [],
        "similar_incidents": similar_incidents or [],
        "recommended_checks": recommended_checks or [],
        "possible_mitigations": possible_mitigations or [],
        "caveats": caveats or [],
        "references": references or [],
    }

    safe_payload = _to_json_safe(payload)

    _log_event("final_report", **safe_payload)
    # return json.dumps(safe_payload, ensure_ascii=False, indent=2)
    return "Report recorded. Proceed to the next action."