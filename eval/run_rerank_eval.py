"""
Rerank evaluation over eval/questions.jsonl.

Pipeline per question: dense search (top-N candidates) -> rerank via the provider's
/rerank endpoint -> metrics. Reports the same hit@k / recall@k / MRR as
run_retrieval_eval.py plus how well the best rerank score separates questions that
have an answer in the corpus from out-of-corpus ones.

Usage:
    python -m eval.run_rerank_eval --models qwen/qwen3-reranker-8b cohere/rerank-v3.5
    python -m eval.run_rerank_eval --doc-text summary_markdown --markdown-chars 4000
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
import urllib.error
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv  # noqa: E402

from eval.run_retrieval_eval import KS, load_questions, mean, score_question  # noqa: E402
from search.qdrant_search_api import QdrantSearchAPI  # noqa: E402

load_dotenv()

QUESTIONS_FILE = Path("eval/questions.jsonl")
RESULTS_DIR = Path("eval/results")


def build_doc_text(payload: dict, mode: str, markdown_chars: int) -> str:
    header = f"{payload.get('name') or ''} ({payload.get('company') or 'unknown'})"
    summary = payload.get("embedding_text") or ""
    if mode == "summary":
        return f"{header}\n{summary}"
    markdown = (payload.get("markdown_content") or "")[:markdown_chars]
    return f"{header}\n{summary}\n\n{markdown}"


def rerank(model: str, query: str, documents: list[str], retries: int = 3) -> list[float]:
    """Returns one relevance score per document, in the input order."""
    base = os.environ["OPENAI_BASE_URL"].rstrip("/")
    body = json.dumps({"model": model, "query": query, "documents": documents, "top_n": len(documents)}).encode()
    request = urllib.request.Request(
        base + "/rerank",
        data=body,
        headers={"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"], "Content-Type": "application/json"},
    )
    for attempt in range(retries):
        try:
            response = json.load(urllib.request.urlopen(request, timeout=120))
            scores = [0.0] * len(documents)
            for item in response.get("results") or response.get("data") or []:
                scores[item["index"]] = float(item.get("relevance_score", item.get("score", 0.0)))
            return scores
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt == retries - 1:
                raise
            time.sleep(2 * (attempt + 1))
    return []


def separation_report(pos_scores: list[float], neg_scores: list[float]) -> dict:
    """Threshold sweep on the best score per question; also ROC AUC."""
    pairs = [(p, n) for p in pos_scores for n in neg_scores]
    auc = mean([1.0 if p > n else 0.5 if p == n else 0.0 for p, n in pairs]) if pairs else 0.0
    best = None
    for t in sorted(set(pos_scores + neg_scores)):
        rejected_neg = sum(s < t for s in neg_scores)
        wrongly_rejected_pos = sum(s < t for s in pos_scores)
        balanced = rejected_neg / len(neg_scores) - wrongly_rejected_pos / len(pos_scores)
        if best is None or balanced > best["balanced"]:
            best = {"threshold": t, "rejected_neg": rejected_neg, "wrongly_rejected_pos": wrongly_rejected_pos, "balanced": balanced}
    return {"auc": auc, **(best or {})}


def evaluate(name: str, questions: list[dict], ranked_by_q: dict[str, list[dict]], score_key: str) -> dict:
    positives, pos_best, neg_best = [], [], []
    by_source: dict[str, list[dict]] = defaultdict(list)
    for q in questions:
        ranked = sorted(ranked_by_q[q["id"]], key=lambda h: -h[score_key])
        best = ranked[0][score_key] if ranked else 0.0
        if q["gold_urls"]:
            m = score_question(q["gold_urls"], [h["url"] for h in ranked])
            positives.append(m)
            by_source[q.get("source", "unknown")].append(m)
            pos_best.append(best)
        else:
            neg_best.append(best)
    sep = separation_report(pos_best, neg_best)
    print(f"\n=== {name} ===")
    print(f"{'source':<26}{'n':>5}{'hit@1':>8}{'hit@3':>8}{'hit@5':>8}{'MRR':>8}")
    for source, rows in sorted(by_source.items()) + [("ALL", positives)]:
        print(f"{source:<26}{len(rows):>5}" + "".join(
            f"{mean([r[k] for r in rows]):>8.2f}" for k in ("hit@1", "hit@3", "hit@5", "rr")))
    print(f"separation: AUC={sep['auc']:.3f}  best threshold={sep.get('threshold', 0):.3f} -> "
          f"rejects {sep.get('rejected_neg')}/{len(neg_best)} negatives, "
          f"wrongly rejects {sep.get('wrongly_rejected_pos')}/{len(pos_best)} positives")
    return {"name": name, "metrics": {k: mean([r[k] for r in positives]) for k in ("hit@1", "hit@3", "hit@5", "rr")}, "separation": sep}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--models", nargs="+", default=["qwen/qwen3-reranker-8b", "cohere/rerank-v3.5", "voyageai/rerank-2.5"])
    parser.add_argument("--doc-text", nargs="+", default=["summary", "summary_markdown"], choices=["summary", "summary_markdown"])
    parser.add_argument("--markdown-chars", type=int, default=4000)
    parser.add_argument("--candidates", type=int, default=20)
    # >2 parallel requests on long documents hits the provider's rate limit
    parser.add_argument("--workers", type=int, default=2)
    args = parser.parse_args()

    api = QdrantSearchAPI.from_env()
    questions = load_questions(QUESTIONS_FILE)

    print(f"Dense retrieval: top-{args.candidates} for {len(questions)} questions...")
    candidates: dict[str, list] = {}
    for q in questions:
        candidates[q["id"]] = api.search(query_text=q["question"], limit=args.candidates).hits

    ranked_by_q = {
        q["id"]: [{"url": h.url, "company": h.company, "dense": h.score} for h in candidates[q["id"]]]
        for q in questions
    }
    summaries = [evaluate("dense only (baseline)", questions, ranked_by_q, "dense")]

    for mode in args.doc_text:
        for model in args.models:
            key = f"{model}|{mode}"
            started = time.time()

            def job(q: dict) -> tuple[str, list[float]]:
                docs = [build_doc_text(h.payload, mode, args.markdown_chars) for h in candidates[q["id"]]]
                return q["id"], rerank(model, q["question"], docs)

            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                for qid, scores in pool.map(job, questions):
                    for hit, s in zip(ranked_by_q[qid], scores):
                        hit[key] = s
            summaries.append(evaluate(f"{model} on {mode} ({time.time() - started:.0f}s)", questions, ranked_by_q, key))

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = RESULTS_DIR / f"rerank_{stamp}.json"
    out.write_text(json.dumps({"summaries": summaries, "ranked": ranked_by_q}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\nSaved to {out}")


if __name__ == "__main__":
    main()
