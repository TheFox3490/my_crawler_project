"""
Stage 4: one LLM call per document on clean markdown -> relevance verdict + structured metadata.

Replaces the old stage 4 (relevance on raw HTML) and stage 6 (metadata on LLM-made markdown).
Category / infrastructure values use the same enums as the agent's search filters.

Outputs per document: enrich.json. Company names and tech-stack terms are normalized afterwards
by pipeline/normalize.py, across the whole corpus at once.

Usage:
    python -m pipeline.enrich                    # all docs with content.md and no enrich.json
    python -m pipeline.enrich --force --only <id>
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from langchain.chat_models import init_chat_model  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402

from pipeline.common import DOCS_DIR, read_json, write_json  # noqa: E402

MAX_INPUT_CHARS = 40_000

# the corpus taxonomy stored in every document's payload (incident_categories, infrastructure)
IncidentCategory = Literal[
    "Database",
    "Network",
    "Security/DDoS",
    "Hardware",
    "Application",
    "Configuration",
    "Deployment",
    "Capacity",
    "Performance/Latency",
    "Data Integrity/Corruption",
    "Human Error/Operational",
    "Authentication/Authorization",
    "Third-party dependency",
    "Unknown",
]

InfrastructureKind = Literal[
    "Cloud",
    "Bare-metal",
    "Network Provider",
    "CDN",
    "DNS",
    "Kubernetes",
    "Datacenter",
    "Third-party service",
    "Message Broker/Queue",
    "Serverless",
    "Virtualization/Hypervisor",
    "Unknown",
]


class IncidentMetadata(BaseModel):
    is_incident_document: bool = Field(
        description="True if the document describes a concrete technical incident/outage/failure (postmortem, incident "
                    "report, status updates with a cause, or a detailed third-party analysis of one). False for essays, "
                    "opinion pieces, generic articles, empty status pages without any cause, listings or error pages.")
    relevance_reason: str = Field(description="One sentence explaining the verdict.")
    document_kind: Literal["postmortem", "incident_report", "status_update", "external_analysis", "not_incident"]
    company: Optional[str] = Field(description="Organization that had the incident, as named in the text.")
    incident_date: Optional[str] = Field(description="Main incident date as YYYY-MM-DD, or null if not stated.")
    title: str = Field(description="Short descriptive title of the incident.")
    short_description: str = Field(description="1-2 sentences: what failed, why, and the impact.")
    symptoms: str = Field(description="Observable symptoms and impact, as concrete as the text allows.")
    root_cause: str = Field(description="Root cause and contributing factors. Empty string if not stated.")
    resolution: str = Field(description="How it was mitigated and resolved. Empty string if not stated.")
    lessons_learned: str = Field(description="Follow-ups, prevention measures, lessons. Empty string if not stated.")
    incident_categories: list[IncidentCategory] = Field(description="All categories that apply.")
    infrastructure: list[InfrastructureKind] = Field(description="Infrastructure kinds involved.")
    tech_stack: list[str] = Field(description="Specific technologies, products and tools involved, as named in the text.")
    key_terms: list[str] = Field(description="Distinctive technical terms a search for this incident would use "
                                             "(error codes, mechanisms, component names), max 12.")


SYSTEM_PROMPT = """You extract structured metadata from incident documents for a searchable postmortem database.
Write all fields in English. Be faithful to the text: do not invent causes, dates or technologies that the
document does not state. Prefer concrete specifics (component names, numbers, error codes) over generic wording,
because these fields are used for search."""


def get_balance() -> float:
    req = urllib.request.Request(os.environ["OPENAI_BASE_URL"].rstrip("/") + "/credits",
                                 headers={"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"]})
    return float(json.load(urllib.request.urlopen(req, timeout=30))["data"]["credits"])


def build_prompt(meta: dict, markdown: str) -> str:
    text = markdown if len(markdown) <= MAX_INPUT_CHARS else (
        markdown[: MAX_INPUT_CHARS - 5000] + "\n\n[... middle of the document omitted ...]\n\n" + markdown[-5000:])
    hint = f"Listed in a curated postmortem list as: {meta.get('name')}"
    if meta.get("description"):
        hint += f" - {meta['description'][:500]}"
    return f"{hint}\nSource URL: {meta['url']}\n\nDOCUMENT:\n{text}"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default=os.getenv("OPENAI_MODEL", "deepseek/deepseek-v4.1-flash"))
    parser.add_argument("--only", nargs="+")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--max-spend", type=float, default=30.0)
    args = parser.parse_args()

    todo = []
    for d in sorted(DOCS_DIR.iterdir()):
        if args.only and d.name not in args.only:
            continue
        if (d / "content.md").exists() and (args.force or not (d / "enrich.json").exists()):
            todo.append(d)

    # measured: ~0.17 RUB billed per document on average (40 RUB for 237 docs), far above list prices
    input_chars = sum(min(len((d / "content.md").read_text(encoding="utf-8")), MAX_INPUT_CHARS) + 1500 for d in todo)
    estimate = len(todo) * 0.17
    balance = get_balance()
    print(f"{len(todo)} documents | ~{input_chars / 4 / 1e6:.2f}M input tokens | estimate ~{estimate:.1f} ₽ | balance {balance:.0f} ₽")
    if estimate > args.max_spend or estimate > balance:
        raise SystemExit("Estimate exceeds --max-spend or balance; aborting.")

    model = init_chat_model(model=args.model, model_provider="openai", base_url=os.environ["OPENAI_BASE_URL"],
                            api_key=os.environ["OPENAI_API_KEY"], temperature=0.0)
    extractor = model.with_structured_output(IncidentMetadata, method="function_calling", include_raw=True)
    lock = threading.Lock()
    stats = Counter()

    def job(d: Path) -> None:
        meta = read_json(d / "meta.json")
        markdown = (d / "content.md").read_text(encoding="utf-8")
        try:
            cost = 0.0
            for _ in range(2):  # the model occasionally returns a value outside the schema; a retry fixes it
                out = extractor.invoke([{"role": "system", "content": SYSTEM_PROMPT},
                                        {"role": "user", "content": build_prompt(meta, markdown)}])
                # the provider reports the billed cost per call; list prices from /models undercount it ~3-4x
                cost += float(((out["raw"].response_metadata or {}).get("token_usage") or {}).get("cost") or 0)
                parsed: IncidentMetadata | None = out.get("parsed")
                if parsed is not None:
                    break
            usage = getattr(out.get("raw"), "usage_metadata", None) or {}
            if parsed is None:
                raise ValueError(f"no structured output: {out.get('parsing_error')}")
            result = {"model": args.model, **parsed.model_dump(),
                      "usage": {"input_tokens": usage.get("input_tokens", 0), "output_tokens": usage.get("output_tokens", 0),
                                "billed_cost_rub": cost}}
            write_json(d / "enrich.json", result)
            with lock:
                stats["ok"] += 1
                stats["relevant" if parsed.is_incident_document else "not_incident"] += 1
                stats["in"] += result["usage"]["input_tokens"]
                stats["out"] += result["usage"]["output_tokens"]
                stats["billed_rub"] += round(cost, 4)
            flag = "  " if parsed.is_incident_document else "NO"
            print(f"{flag} {d.name} {parsed.document_kind:<17} {(parsed.company or '-')[:20]:<20} {parsed.title[:60]}")
        except Exception as e:
            with lock:
                stats["error"] += 1
            print(f"ERR {d.name} {type(e).__name__}: {str(e)[:150]}")

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        list(pool.map(job, todo))

    print(f"\n{dict(stats)} | balance now {get_balance():.2f} ₽")


if __name__ == "__main__":
    main()
