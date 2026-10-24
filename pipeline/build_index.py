"""
Stage 6: build the search dataset from enriched documents and upload it to a Qdrant collection.

Only documents judged to be incidents are indexed. Company and tech-stack values go through the
corpus-wide normalization map (data/normalization.json). The embedded text keeps the same composition as the
old pipeline (company, short description, symptoms, root cause, resolution, lessons) so that comparing
collections isolates the effect of the new data; changing what is embedded is a separate experiment.

Payload field names match what search/qdrant_search_api.py and the agent tools read.

Usage (the index the agent searches is built by build_index, chunk, then add_sparse; see README):
    python -m pipeline.build_index                         # -> incident_documents_v3 (dense, aspect vectors)
    python -m pipeline.build_index --layout single --collection my_coll --recreate
"""
from __future__ import annotations

import argparse
import os
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from openai import OpenAI  # noqa: E402
from qdrant_client import QdrantClient, models  # noqa: E402

from pipeline.common import DATA_DIR, DOCS_DIR, canonical_url, read_json, write_jsonl  # noqa: E402
from pipeline.normalize import NORMALIZATION_FILE  # noqa: E402

DATASET_FILE = DATA_DIR / "qdrant_ready_v2.jsonl"


def to_rfc3339(date: str | None) -> str | None:
    try:
        return datetime.strptime(date or "", "%Y-%m-%d").strftime("%Y-%m-%dT00:00:00Z")
    except ValueError:
        return None


def unique(values: list) -> list:
    return list(dict.fromkeys(v for v in values if v))


def build_rows() -> list[dict]:
    norm = read_json(NORMALIZATION_FILE, {"company": {}, "tech": {}})
    rows = []
    for d in sorted(DOCS_DIR.iterdir()):
        enrich, meta = read_json(d / "enrich.json"), read_json(d / "meta.json")
        if not enrich or not meta or not enrich.get("is_incident_document"):
            continue
        company_raw = enrich.get("company")
        company = norm["company"].get(company_raw, {}) if company_raw else {}
        organization = company.get("organization") or company_raw
        tech = unique([norm["tech"].get(t, t) for t in enrich.get("tech_stack", [])])
        key_terms = unique(enrich.get("key_terms", []))
        embedding_text = "\n\n".join(p.strip() for p in [
            organization or "", enrich["short_description"], enrich["symptoms"], enrich["root_cause"],
            enrich["resolution"], enrich["lessons_learned"]] if p and p.strip())
        rows.append({
            "qdrant_point_id": str(uuid5(NAMESPACE_URL, canonical_url(meta["url"]))),
            "doc_id": meta["doc_id"],
            "url": meta["url"],
            "listed_urls": meta.get("listed_urls") or [meta["url"]],
            "wayback_url": meta.get("wayback_url"),
            "fetch_method": meta["method"],
            "name": meta.get("name") or organization,
            "title": enrich["title"],
            "description": meta.get("description") or "",
            "company": organization,
            "company_division": company.get("division"),
            "company_raw": company_raw,
            "date": to_rfc3339(enrich.get("incident_date")),
            "document_kind": enrich["document_kind"],
            "short_description": enrich["short_description"],
            "incident_categories": unique(enrich.get("incident_categories", [])),
            "infrastructure": unique(enrich.get("infrastructure", [])),
            "tech_stack": tech,
            "tech_stack_raw": enrich.get("tech_stack", []),
            "tech_stack_text": " ".join(tech).lower(),
            "key_terms": key_terms,
            "key_terms_text": " ".join(key_terms).lower(),
            "symptoms": enrich["symptoms"],
            "root_cause": enrich["root_cause"],
            "resolution": enrich["resolution"],
            "lessons_learned": enrich["lessons_learned"],
            "markdown_content": (d / "content.md").read_text(encoding="utf-8").strip(),
            "embedding_text": embedding_text,
        })
    return rows


def aspect_texts(row: dict) -> dict[str, str]:
    """
    Named vectors for --layout aspects. `full` is the single-vector text of the v2 index, kept so that the
    same collection can compare one long vector against short per-aspect ones.
    """
    company = row["company"] or ""
    return {
        "full": row["embedding_text"],
        "summary": f"{company}\n{row['title']}\n{row['short_description']}".strip(),
        "symptoms": f"{company}\n{row['symptoms']}".strip(),
        "cause": f"{company}\n{row['root_cause']}".strip(),
        "fix": f"{company}\n{row['resolution']}\n\n{row['lessons_learned']}".strip(),
    }


def qdrant_client() -> QdrantClient:
    if os.getenv("QDRANT_LOCAL_MODE", "false").lower() == "true":
        return QdrantClient(path=os.getenv("QDRANT_LOCAL_PATH") or "qdrant_local_data")
    return QdrantClient(url=os.environ["QDRANT_URL"], api_key=os.getenv("QDRANT_API_KEY") or None)


def create_indexes(client: QdrantClient, collection: str) -> None:
    for field in ("url", "doc_id", "company", "company_division", "document_kind",
                  "incident_categories", "tech_stack", "infrastructure", "key_terms"):
        client.create_payload_index(collection, field, models.PayloadSchemaType.KEYWORD, wait=True)
    client.create_payload_index(collection, "date", models.PayloadSchemaType.DATETIME, wait=True)
    text_index = models.TextIndexParams(type=models.TextIndexType.TEXT, tokenizer=models.TokenizerType.WORD,
                                        lowercase=True, min_token_len=2, max_token_len=64)
    for field in ("tech_stack_text", "key_terms_text"):
        client.create_payload_index(collection, field, text_index, wait=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--collection", default="incident_documents_v3")
    parser.add_argument("--recreate", action="store_true")
    parser.add_argument("--batch", type=int, default=16)
    parser.add_argument("--layout", choices=["single", "aspects"], default="aspects",
                        help="aspects: named vectors full/summary/symptoms/cause/fix (what the agent searches); "
                             "single: one vector per doc (the v2 baseline)")
    args = parser.parse_args()

    rows = build_rows()
    write_jsonl(DATASET_FILE, rows)
    print(f"{len(rows)} incident documents -> {DATASET_FILE}")
    print("  document_kind:", dict(Counter(r["document_kind"] for r in rows)))
    print("  fetch_method:", dict(Counter(r["fetch_method"] for r in rows)))
    print("  with date:", sum(bool(r["date"]) for r in rows), "| organizations:", len({r["company"] for r in rows}))

    model = os.getenv("OPENAI_EMBEDDING_MODEL")
    if not model:
        raise SystemExit("OPENAI_EMBEDDING_MODEL is not set")
    oai = OpenAI(base_url=os.environ["OPENAI_BASE_URL"], api_key=os.environ["OPENAI_API_KEY"])
    client = qdrant_client()

    billed = 0.0

    def embed(texts: list[str]) -> list[list[float]]:
        nonlocal billed
        out = []
        for i in range(0, len(texts), args.batch):
            r = oai.embeddings.create(model=model, input=texts[i: i + args.batch])
            out += [item.embedding for item in r.data]
            billed += float((getattr(r, "usage", None) and (r.usage.model_extra or {}).get("cost")) or 0)
        return out

    if args.layout == "single":
        vectors = embed([row["embedding_text"] for row in rows])
        dim = len(vectors[0])
        vectors_config = models.VectorParams(size=dim, distance=models.Distance.COSINE)
    else:
        texts = [aspect_texts(row) for row in rows]
        names = list(texts[0])
        per_name = {name: embed([t[name] for t in texts]) for name in names}
        vectors = [{name: per_name[name][i] for name in names} for i in range(len(rows))]
        dim = len(per_name[names[0]][0])
        vectors_config = {name: models.VectorParams(size=dim, distance=models.Distance.COSINE) for name in names}

    if args.recreate and client.collection_exists(args.collection):
        client.delete_collection(args.collection)
    if not client.collection_exists(args.collection):
        client.create_collection(args.collection, vectors_config=vectors_config)
        create_indexes(client, args.collection)

    points = [models.PointStruct(id=row["qdrant_point_id"], vector=vec,
                                 payload={k: v for k, v in row.items() if k != "qdrant_point_id"})
              for row, vec in zip(rows, vectors)]
    for i in range(0, len(points), 64):
        client.upsert(args.collection, points=points[i: i + 64], wait=True)
    print(f"upserted {len(points)} points into '{args.collection}' (layout {args.layout}, dim {dim}) | "
          f"embedding cost billed: {billed:.2f} RUB | collection size {client.count(args.collection).count}")


if __name__ == "__main__":
    main()
