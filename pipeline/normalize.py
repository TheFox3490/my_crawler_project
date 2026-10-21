"""
Stage 5: corpus-wide normalization of company names and tech-stack terms.

Collects every distinct value from enrich.json files and asks the LLM, in batches, for a canonical form:
  company     -> {"organization": parent org used for filtering, "division": product line shown to users}
  tech_stack  -> canonical technology name, or null for things that are not technologies
                 (regions, internal component names, generic words)
The mapping is saved to data/normalization.json and applied when the search dataset is built.
Already-mapped values are reused, so re-running after adding documents only maps new values.

Usage:
    python -m pipeline.normalize
"""
from __future__ import annotations

import json
import os
import sys
from collections import Counter
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from langchain.chat_models import init_chat_model  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from pipeline.common import DATA_DIR, DOCS_DIR, read_json, write_json  # noqa: E402

NORMALIZATION_FILE = DATA_DIR / "normalization.json"
BATCH = 150


class CompanyMapping(BaseModel):
    raw: str
    organization: str
    division: Optional[str]


class CompanyBatch(BaseModel):
    items: list[CompanyMapping]


class TechMapping(BaseModel):
    raw: str
    canonical: Optional[str]


class TechBatch(BaseModel):
    items: list[TechMapping]


COMPANY_PROMPT = """Normalize organization names from incident postmortems.
For each raw value return:
- organization: the parent organization's common short name (e.g. "Google", "Amazon", "Microsoft", "Meta", "Cloudflare").
- division: the product line or division if the raw value names one (e.g. "Google Cloud", "AWS", "Azure", "Facebook",
  "GitHub" stays organization "GitHub" because it is the common name people use), otherwise null.
Use exactly the same spelling for the same organization across all items. Return one item per raw value, in order.

Raw values:
{values}"""

TECH_PROMPT = """Normalize technology names extracted from incident postmortems into canonical names for filtering.
Rules:
- Merge spelling variants and hosted flavours into the base technology: "Postgres", "Postgres 9.6", "RDS PostgreSQL",
  "Heroku Postgres" -> "PostgreSQL"; "MySQL read replicas" -> "MySQL"; "k8s" -> "Kubernetes".
- Keep well-known managed services as their own names when they are a distinct product (e.g. "Amazon S3",
  "Amazon EBS", "Google Cloud Spanner", "Amazon DynamoDB").
- Return null for things that are not technologies a person would filter by: regions or zones ("us-central1"),
  company-internal component names, team names, generic words ("database", "servers", "API").
Use exactly the same spelling for the same technology across all items. Return one item per raw value, in order.

Raw values:
{values}"""


def batched(values: list[str], size: int):
    for i in range(0, len(values), size):
        yield values[i: i + size]


def main() -> None:
    enrich = [read_json(d / "enrich.json") for d in sorted(DOCS_DIR.iterdir()) if (d / "enrich.json").exists()]
    companies = Counter(e["company"] for e in enrich if e.get("company"))
    techs = Counter(t for e in enrich for t in e.get("tech_stack", []))
    mapping = read_json(NORMALIZATION_FILE, {"company": {}, "tech": {}})
    new_companies = [c for c in companies if c not in mapping["company"]]
    new_techs = [t for t in techs if t not in mapping["tech"]]
    print(f"documents: {len(enrich)} | companies: {len(companies)} ({len(new_companies)} new) | "
          f"tech terms: {len(techs)} ({len(new_techs)} new)")

    model = init_chat_model(model=os.getenv("OPENAI_MODEL", "deepseek/deepseek-v4.1-flash"), model_provider="openai",
                            base_url=os.environ["OPENAI_BASE_URL"], api_key=os.environ["OPENAI_API_KEY"], temperature=0.0)

    # all companies in one call so the model sees every variant together
    if new_companies:
        known = sorted({v["organization"] for v in mapping["company"].values()})
        prompt = COMPANY_PROMPT.format(values="\n".join(new_companies))
        if known:
            prompt += "\n\nAlready used organization names (reuse them): " + ", ".join(known)
        out = model.with_structured_output(CompanyBatch, method="function_calling").invoke(prompt)
        for item in out.items:
            mapping["company"][item.raw] = {"organization": item.organization, "division": item.division}

    for chunk in batched(sorted(new_techs, key=str.lower), BATCH):
        known = sorted({v for v in mapping["tech"].values() if v})
        prompt = TECH_PROMPT.format(values="\n".join(chunk))
        if known:
            prompt += "\n\nAlready used canonical names (reuse them when they fit): " + ", ".join(known)
        out = model.with_structured_output(TechBatch, method="function_calling").invoke(prompt)
        for item in out.items:
            mapping["tech"][item.raw] = item.canonical
        print(f"  mapped {len(chunk)} tech terms")

    missing = [c for c in companies if c not in mapping["company"]] + [t for t in techs if t not in mapping["tech"]]
    write_json(NORMALIZATION_FILE, mapping)
    canon_tech = Counter(mapping["tech"].get(t) for t in techs.elements() if mapping["tech"].get(t))
    print(f"organizations: {len(set(v['organization'] for v in mapping['company'].values()))} | "
          f"canonical tech: {len(canon_tech)} (dropped as non-tech: {sum(1 for t in techs if t in mapping['tech'] and mapping['tech'][t] is None)})")
    print("top tech:", canon_tech.most_common(15))
    if missing:
        print(f"WARNING: {len(missing)} values left unmapped (model skipped them): {missing[:10]}")


if __name__ == "__main__":
    main()
