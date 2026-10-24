"""
Retrieval evaluation over eval/questions.jsonl.

Runs every question through QdrantSearchAPI.search (plain semantic search, no filters)
and reports hit@k, recall@k and MRR per question type and language.
For negative questions (no gold docs) it reports the top-1 score so a
"nothing relevant" threshold can be chosen.

Usage:
    uv run python -m eval.run_retrieval_eval
    uv run python -m eval.run_retrieval_eval --limit 10 --tag baseline
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.common import canonical_url  # noqa: E402
from search.qdrant_search_api import QdrantSearchAPI  # noqa: E402

QUESTIONS_FILE = Path("eval/questions.jsonl")
RESULTS_DIR = Path("eval/results")
KS = (1, 3, 5, 10)


def load_questions(path: Path) -> list[dict]:
    with path.open("r", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def score_question(gold: list[str], ranked_urls: list[str]) -> dict:
    # canonical form: the same document may be stored under its live URL or a Wayback snapshot URL
    gold_set = {canonical_url(u) for u in gold}
    ranked_urls = [canonical_url(u) for u in ranked_urls if u]
    first_rank = next((i + 1 for i, u in enumerate(ranked_urls) if u in gold_set), None)
    metrics = {"rr": 1.0 / first_rank if first_rank else 0.0, "first_rank": first_rank}
    for k in KS:
        found = gold_set & set(ranked_urls[:k])
        metrics[f"hit@{k}"] = 1.0 if found else 0.0
        metrics[f"recall@{k}"] = len(found) / len(gold_set)
    return metrics


def make_searcher(vectors: list[str] | None, chunks: str | None = None, bm25: bool = False, expand: bool = False):
    """
    Plain single-vector search; multi-vector RRF over named document vectors; or, with a chunk collection
    and/or BM25, hybrid search (vectors may be "none" to leave the dense document list out).
    """
    api = QdrantSearchAPI.from_env()
    if chunks or bm25:
        from search.hybrid_search import HybridSearch

        return HybridSearch(api, [v for v in (vectors or []) if v != "none"], chunks, sparse=bm25, expand=expand)
    if not vectors:
        return api
    from search.multi_search import MultiVectorSearch

    return MultiVectorSearch(api, vectors)


def mean(values: list[float]) -> float:
    return statistics.fmean(values) if values else 0.0


def print_table(title: str, groups: dict[str, list[dict]]) -> None:
    cols = ["n", "hit@1", "hit@5", "recall@5", "recall@10", "MRR"]
    print(f"\n{title}")
    print(f"{'group':<12}" + "".join(f"{c:>10}" for c in cols))
    for name, rows in sorted(groups.items()):
        values = [
            len(rows),
            mean([r["hit@1"] for r in rows]),
            mean([r["hit@5"] for r in rows]),
            mean([r["recall@5"] for r in rows]),
            mean([r["recall@10"] for r in rows]),
            mean([r["rr"] for r in rows]),
        ]
        print(f"{name:<12}" + f"{values[0]:>10}" + "".join(f"{v:>10.2f}" for v in values[1:]))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--tag", default="semantic_baseline")
    parser.add_argument("--vectors", nargs="+", default=None,
                        help="named vectors to search and fuse with RRF (collection built with --layout aspects)")
    parser.add_argument("--chunks", default=None, help="chunk collection for hybrid document + passage search")
    parser.add_argument("--bm25", action="store_true", help="add BM25 lists (collections built by pipeline/add_sparse.py)")
    parser.add_argument("--expand", action="store_true", help="expand BM25 queries with technology synonyms")
    args = parser.parse_args()

    api = make_searcher(args.vectors, args.chunks, args.bm25, args.expand)
    questions = load_questions(QUESTIONS_FILE)

    results = []
    for q in questions:
        response = api.search(query_text=q["question"], limit=args.limit)
        ranked = [
            {"url": hit.url, "company": hit.company, "score": hit.score}
            for hit in response.hits
        ]
        ranked_urls = [h["url"] for h in ranked]
        row = {**q, "ranked": ranked, "top1_score": ranked[0]["score"] if ranked else None}
        if q["gold_urls"]:
            row.update(score_question(q["gold_urls"], ranked_urls))
        results.append(row)

        status = ""
        if q["gold_urls"]:
            status = f"rank={row['first_rank'] or '-':<3} recall@5={row['recall@5']:.2f}"
        print(f"{q['id']:<4} {q['type']:<9} {q['lang']}  top1={row['top1_score']:.3f}  {status}")

    positives = [r for r in results if r["gold_urls"]]
    negatives = [r for r in results if not r["gold_urls"]]

    by_source: dict[str, list[dict]] = defaultdict(list)
    for r in positives:
        by_source[r.get("source", "unknown")].append(r)
    by_source["ALL"] = positives
    print_table("By source", by_source)

    for source, rows in sorted(by_source.items()):
        if source == "ALL":
            continue
        by_type: dict[str, list[dict]] = defaultdict(list)
        by_lang: dict[str, list[dict]] = defaultdict(list)
        for r in rows:
            by_type[r["type"]].append(r)
            by_lang[r["lang"]].append(r)
        print_table(f"[{source}] by question type", by_type)
        print_table(f"[{source}] by language", by_lang)

    pos_top1 = sorted(r["top1_score"] for r in positives)
    neg_top1 = sorted(r["top1_score"] for r in negatives)
    print("\nTop-1 score: positives vs negatives")
    print(f"  positives: min={pos_top1[0]:.3f} median={statistics.median(pos_top1):.3f} max={pos_top1[-1]:.3f}")
    if neg_top1:
        print(f"  negatives: min={neg_top1[0]:.3f} median={statistics.median(neg_top1):.3f} max={neg_top1[-1]:.3f}")
        overlap = sum(1 for s in pos_top1 if s <= neg_top1[-1])
        print(f"  positives scoring at or below the best negative: {overlap}/{len(pos_top1)}")

    misses = [r for r in positives if not r["hit@5"]]
    if misses:
        print("\nMisses at k=5:")
        for r in misses:
            got = ", ".join(f"{h['company']}({h['score']:.2f})" for h in r["ranked"][:3])
            print(f"  {r['id']} [{r['type']}/{r['lang']}] {r['question'][:70]}")
            print(f"       expected: {', '.join(r['gold_companies'])} | got: {got}")

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = RESULTS_DIR / f"retrieval_{args.tag}_{stamp}.jsonl"
    with out.open("w", encoding="utf-8") as f:
        for r in results:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"\nSaved per-question results to {out}")


if __name__ == "__main__":
    main()
