"""
Baseline without an agent: the whole corpus catalog goes into the model context, no tools.

Answers the same subset as run_agent_eval.py with the same model and behaviour rules, and writes
rows in the same format, so the file can be graded with eval/rejudge.py and compared directly.

Catalog variants:
  short - company, date, url, one-line description (~8k tokens)
  full  - the same summary text the vector index is built from (~40k tokens)

Usage:
    python -m eval.run_catalog_baseline --variants short full
    python -m eval.rejudge eval/results/catalog_<stamp>.jsonl
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from langchain.chat_models import init_chat_model  # noqa: E402

from eval.run_agent_eval import (  # noqa: E402
    CORPUS_FILE, JUDGE_MODEL, QUESTIONS_FILE, RESULTS_DIR, SUBSET_FILE, URL_RE,
    content_to_text, fetch_prices, get_balance, is_russian, judge, normalize_url,
)

SYSTEM_PROMPT = """You are an incident-analysis assistant. Below is the COMPLETE catalog of a database of public
incident postmortems. It is everything you have: there are no other documents and no tools.

Rules:
- Ground the answer in catalog entries. Cite the URL of every incident you rely on, exactly as given.
- If no catalog entry matches the user's situation, say clearly that the database has no direct precedent.
  You may offer analogies, but label them explicitly as analogies, not as the same case.
- Do not invent incidents, details or URLs that are not in the catalog.
- Answer in the language of the user's question.
- Be concise and practical.

CATALOG:
{catalog}
"""


def build_catalog(corpus: list[dict], variant: str) -> str:
    entries = []
    for i, d in enumerate(corpus):
        date = (d.get("date") or "")[:10] or "unknown date"
        if variant == "short":
            entries.append(f"[{i}] {d['company']} ({date}) {d['url']}\n{d['short_description']}")
        else:
            entries.append(f"[{i}] {d['company']} ({date}) {d['url']}\n{d['embedding_text']}")
    return "\n\n".join(entries)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default=os.getenv("OPENAI_MODEL", "deepseek/deepseek-v4.1-flash"))
    parser.add_argument("--variants", nargs="+", default=["short", "full"], choices=["short", "full"])
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--max-spend", type=float, default=40.0)
    args = parser.parse_args()

    questions = {q["id"]: q for q in (json.loads(l) for l in QUESTIONS_FILE.read_text(encoding="utf-8").splitlines() if l.strip())}
    subset = [questions[i] for i in json.loads(SUBSET_FILE.read_text(encoding="utf-8"))]
    corpus_by_url: dict[str, dict] = {}
    for line in CORPUS_FILE.read_text(encoding="utf-8").splitlines():
        if line.strip():
            d = json.loads(line)
            corpus_by_url[d["url"]] = d  # dedupe by url, same as the vector index
    corpus = list(corpus_by_url.values())
    corpus_norm = {normalize_url(u) for u in corpus_by_url}

    prices = fetch_prices()
    price_in, price_out = prices[args.model]
    catalogs = {v: build_catalog(corpus, v) for v in args.variants}
    # ~4 chars per token
    estimate = sum(len(subset) * ((len(c) / 4 + 500) * price_in + 2_000 * price_out) for c in catalogs.values())
    balance = get_balance()
    print(f"{len(subset)} questions | catalog chars: " + ", ".join(f"{v}={len(c)}" for v, c in catalogs.items())
          + f" | estimate ~{estimate:.1f} ₽ | balance {balance:.0f} ₽")
    if estimate > args.max_spend or estimate > balance:
        raise SystemExit("Estimate exceeds --max-spend or balance; aborting.")

    model = init_chat_model(model=args.model, model_provider="openai", base_url=os.environ["OPENAI_BASE_URL"],
                            api_key=os.environ["OPENAI_API_KEY"], temperature=0.0)
    judge_model = init_chat_model(model=JUDGE_MODEL, model_provider="openai", base_url=os.environ["OPENAI_BASE_URL"],
                                  api_key=os.environ["OPENAI_API_KEY"], temperature=0.0)

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_path = RESULTS_DIR / f"catalog_{stamp}.jsonl"
    write_lock = threading.Lock()

    for variant, catalog in catalogs.items():
        system = SYSTEM_PROMPT.format(catalog=catalog)
        label = f"catalog_{variant}:{args.model}"

        def job(q: dict) -> None:
            started = time.time()
            error, text, tin, tout = None, "", 0, 0
            try:
                response = model.invoke([{"role": "system", "content": system}, {"role": "user", "content": q["question"]}])
                text = content_to_text(response.content).strip()
                usage = getattr(response, "usage_metadata", None) or {}
                tin, tout = usage.get("input_tokens", 0), usage.get("output_tokens", 0)
            except Exception as e:
                error = f"{type(e).__name__}: {str(e)[:300]}"
            cited = {normalize_url(u) for u in URL_RE.findall(text)}
            gold = {normalize_url(u) for u in q["gold_urls"]}
            verdict = judge(judge_model, q, text, corpus_by_url)
            jin, jout = verdict.pop("_usage", (0, 0))
            row = {
                "model": label, "id": q["id"], "source": q["source"], "type": q["type"], "lang": q["lang"],
                "question": q["question"], "gold_urls": q["gold_urls"], "error": error,
                "latency_s": round(time.time() - started, 1), "tool_calls": [], "trace": [],
                "input_tokens": tin, "output_tokens": tout, "cost_rub": tin * price_in + tout * price_out,
                "judge_cost_rub": jin * prices[JUDGE_MODEL][0] + jout * prices[JUDGE_MODEL][1],
                "gold_seen": True if gold else None,  # the whole catalog is in context
                "gold_cited": bool(gold & cited) if gold else None,
                "cited": sorted(cited), "cited_not_in_corpus": sorted(cited - corpus_norm), "cited_not_seen": [],
                "lang_ok": is_russian(text) == (q["lang"] == "ru") if text else False,
                "judge": verdict, "answer": text,
            }
            with write_lock:
                with out_path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(f"[{label}] {q['id']:<7} {verdict.get('verdict', '?'):<9} {row['latency_s']:>5.0f}s "
                  f"{row['cost_rub']:.2f}₽ {('ERR ' + error[:60]) if error else ''}")

        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            list(pool.map(job, subset))

    print(f"\nbalance now {get_balance():.2f} | results: {out_path}")


if __name__ == "__main__":
    main()
