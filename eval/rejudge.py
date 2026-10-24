"""
Re-grade saved agent answers with another judge, without re-running the agents.

1. A second judge grades every answer in a results file produced by run_agent_eval.py.
2. Where its verdict differs from the original judge, an arbiter model grades again;
   the final verdict is the arbiter's. Where both judges agree, that verdict is final.
3. Prints judge agreement and the per-model table on final verdicts.

Usage:
    python -m eval.rejudge eval/results/agent_<stamp>.jsonl
    python -m eval.rejudge <file> --judge anthropic/claude-haiku-5.5 --arbiter anthropic/claude-sonnet-5.5
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from langchain.chat_models import init_chat_model  # noqa: E402

from eval.run_agent_eval import CORPUS_FILE, QUESTIONS_FILE, fetch_prices, get_balance, judge, normalize_url  # noqa: E402

SCORE = {"correct": 1.0, "partial": 0.5, "wrong": 0.0}


def make_model(name: str):
    return init_chat_model(model=name, model_provider="openai", base_url=os.environ["OPENAI_BASE_URL"],
                           api_key=os.environ["OPENAI_API_KEY"], temperature=0.0)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("results_file")
    parser.add_argument("--judge", default="anthropic/claude-haiku-5.5")
    parser.add_argument("--arbiter", default="anthropic/claude-sonnet-5.5")
    parser.add_argument("--workers", type=int, default=3)
    args = parser.parse_args()

    path = Path(args.results_file)
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    questions = {q["id"]: q for q in (json.loads(l) for l in QUESTIONS_FILE.read_text(encoding="utf-8").splitlines() if l.strip())}
    corpus = {normalize_url(d["url"]): d
              for d in (json.loads(l) for l in CORPUS_FILE.read_text(encoding="utf-8").splitlines() if l.strip())}
    prices = fetch_prices()
    for m in (args.judge, args.arbiter):
        if m not in prices:
            raise SystemExit(f"Model not available at provider: {m}")
    print(f"{len(rows)} answers | balance before {get_balance():.2f}")

    judge_model, arbiter_model = make_model(args.judge), make_model(args.arbiter)
    spent = defaultdict(float)

    def grade(model_name: str, model, row: dict) -> dict:
        # the gold the run was evaluated with (run_agent_eval leaves out gold docs outside its corpus)
        question = {**questions[row["id"]], "gold_urls": row["gold_urls"]}
        verdict = judge(model, question, row["answer"], corpus)
        tin, tout = verdict.pop("_usage", (0, 0))
        spent[model_name] += tin * prices[model_name][0] + tout * prices[model_name][1]
        return verdict

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        second = list(pool.map(lambda r: grade(args.judge, judge_model, r), rows))
    for row, v in zip(rows, second):
        row["judge_original"] = row["judge"]
        row["judge_second"] = v

    disputed = [r for r in rows if r["judge_original"].get("verdict") != r["judge_second"].get("verdict")]
    print(f"agreement {args.judge} vs original: {1 - len(disputed) / len(rows):.2%} ({len(rows) - len(disputed)}/{len(rows)})")
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        arbitrated = list(pool.map(lambda r: grade(args.arbiter, arbiter_model, r), disputed))
    for row, v in zip(disputed, arbitrated):
        row["judge_arbiter"] = v

    for row in rows:
        row["final_verdict"] = (row.get("judge_arbiter") or row["judge_second"]).get("verdict")

    print("\nDisputed answers:")
    for r in disputed:
        print(f"  {r['model']:<30} {r['id']:<7} original={r['judge_original'].get('verdict'):<8} "
              f"second={r['judge_second'].get('verdict'):<8} arbiter={r['judge_arbiter'].get('verdict'):<8} "
              f"| {r['judge_arbiter'].get('reason', '')[:110]}")
    side = Counter(
        "original" if r["judge_arbiter"].get("verdict") == r["judge_original"].get("verdict")
        else "second" if r["judge_arbiter"].get("verdict") == r["judge_second"].get("verdict")
        else "neither"
        for r in disputed
    )
    print(f"arbiter sided with: {dict(side)}")

    print(f"\n{'model':<32}{'n':>4}{'orig':>7}{'final':>7}{'pos':>7}{'neg':>7}  verdicts")
    by_model: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_model[r["model"]].append(r)
    for model, rs in by_model.items():
        s = lambda xs, key: statistics.fmean([SCORE.get(key(x), 0.0) for x in xs]) if xs else 0.0
        final = lambda x: x["final_verdict"]
        pos = [r for r in rs if r["gold_urls"]]
        neg = [r for r in rs if not r["gold_urls"]]
        print(f"{model:<32}{len(rs):>4}{s(rs, lambda x: x['judge_original'].get('verdict')):>7.2f}"
              f"{s(rs, final):>7.2f}{s(pos, final):>7.2f}{s(neg, final):>7.2f}  {dict(Counter(final(r) for r in rs))}")

    out = path.with_name(path.stem + "_rejudged.jsonl")
    out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    print(f"\njudge cost: " + ", ".join(f"{m} {c:.1f} ₽" for m, c in spent.items())
          + f" | balance now {get_balance():.2f} | saved {out}")


if __name__ == "__main__":
    main()
