"""
Layer-4 evaluation: hybrid candidates (union of the top-N of every retrieval list) reranked by a cross-encoder.

Candidates are computed once per question and cached, so every reranker variant sees exactly the same set.
Reports:
  - candidate recall: share of answerable questions whose gold document is among the candidates (the ceiling)
  - per variant: hit@1/3/5, MRR, separation of answerable vs out-of-corpus questions, billed cost

Document text variants:
  summary_chunk  title + summary fields + best matching passage
  full_doc       title + the whole markdown (truncated to --full-chars)

Usage:
    QDRANT_COLLECTION=incident_documents_v4 python -m eval.run_rerank_eval2 --chunks incident_chunks_v4
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from eval.run_agent_eval import get_balance  # noqa: E402
from eval.run_rerank_eval import evaluate, rerank  # noqa: E402
from eval.run_retrieval_eval import load_questions, score_question  # noqa: E402
from search.hybrid_search import HybridSearch  # noqa: E402
from search.qdrant_search_api import QdrantSearchAPI  # noqa: E402

QUESTIONS_FILE = Path("eval/questions.jsonl")
RESULTS_DIR = Path("eval/results")
DOC_VECTORS = ["full", "summary", "symptoms", "cause", "fix"]


def doc_text(payload: dict, variant: str, full_chars: int) -> str:
    header = f"{payload.get('title') or payload.get('name') or ''} ({payload.get('company') or 'unknown'})"
    if variant == "full_doc":
        return f"{header}\n\n{(payload.get('markdown_content') or '')[:full_chars]}"
    summary = payload.get("embedding_text") or ""
    chunk = (payload.get("best_chunk") or {}).get("text") or ""
    return f"{header}\n{summary}" + (f"\n\nRelevant passage:\n{chunk}" if chunk else "")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--chunks", default="incident_chunks_v4")
    parser.add_argument("--per-list", type=int, default=20)
    parser.add_argument("--expand", action="store_true")
    parser.add_argument("--full-chars", type=int, default=30000)
    parser.add_argument("--variants", nargs="+",
                        default=["voyageai/rerank-2.5:summary_chunk", "voyageai/rerank-2.5:full_doc", "cohere/rerank-v3.5:full_doc"])
    parser.add_argument("--workers", type=int, default=2)
    args = parser.parse_args()

    questions = load_questions(QUESTIONS_FILE)
    searcher = HybridSearch(QdrantSearchAPI.from_env(), DOC_VECTORS, args.chunks, sparse=True, expand=args.expand)

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    cache = RESULTS_DIR / f"candidates_{os.environ.get('QDRANT_COLLECTION')}_{args.per_list}{'_expand' if args.expand else ''}.json"
    if cache.exists():
        cand = json.loads(cache.read_text(encoding="utf-8"))
    else:
        cand = {}
        for q in questions:
            hits = searcher.candidates(query_text=q["question"], per_list=args.per_list)
            cand[q["id"]] = [{"url": h.url, "company": h.company, "rrf": h.score, "payload": h.payload} for h in hits]
        cache.write_text(json.dumps(cand, ensure_ascii=False), encoding="utf-8")

    sizes = [len(c) for c in cand.values()]
    positives = [q for q in questions if q["gold_urls"]]
    # reciprocal rank > 0 means a gold document appears somewhere in the candidate list
    in_cands = sum(1 for q in positives if score_question(q["gold_urls"], [c["url"] for c in cand[q["id"]]])["rr"] > 0)
    print(f"candidates per question: min {min(sizes)} median {sorted(sizes)[len(sizes) // 2]} max {max(sizes)}")
    print(f"candidate recall (gold among candidates): {in_cands}/{len(positives)} = {in_cands / len(positives):.3f}")

    ranked_by_q = {q["id"]: [{"url": c["url"], "company": c["company"], "rrf": c["rrf"]} for c in cand[q["id"]]] for q in questions}
    summaries = [evaluate("hybrid candidates, RRF order (no rerank)", questions, ranked_by_q, "rrf")]

    for variant in args.variants:
        model, text_variant = variant.rsplit(":", 1)
        key = f"{model}|{text_variant}"
        before, started = get_balance(), time.time()

        def job(q: dict) -> tuple[str, list[float]]:
            docs = [doc_text(c["payload"], text_variant, args.full_chars) for c in cand[q["id"]]]
            return q["id"], rerank(model, q["question"], docs) if docs else []

        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for qid, scores in pool.map(job, questions):
                for item, s in zip(ranked_by_q[qid], scores):
                    item[key] = s
        cost = before - get_balance()
        summaries.append(evaluate(f"{variant} ({time.time() - started:.0f}s, billed {cost:.1f} RUB)", questions, ranked_by_q, key))

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = RESULTS_DIR / f"rerank2_{stamp}.json"
    out.write_text(json.dumps({"summaries": summaries, "ranked": ranked_by_q}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\nSaved to {out}")


if __name__ == "__main__":
    main()
