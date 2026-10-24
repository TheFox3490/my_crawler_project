"""
End-to-end evaluation of the incident agent on a fixed subset of eval/questions.jsonl.

For every (model, question) pair the agent runs once, unchanged, with a fresh thread.
Measured automatically:
  - gold docs seen in search results / opened via details tools / cited in the answer
  - hallucinated citations: URLs cited that are not in the corpus, or not seen in this run
  - answer language matches question language
  - tool calls, latency, token usage and cost (provider prices from /models)
Judged by a separate LLM (not one of the compared models):
  - positives: is the answer correct and grounded in the gold incident(s)
  - negatives: does it say there is no matching precedent, and label analogies as analogies

Usage:
    python -m eval.run_agent_eval --models deepseek/deepseek-v4.1-flash openai/gpt-oss-120b --limit 2
    python -m eval.run_agent_eval  # all default models on the whole subset
    # agent variants per model: reasoning sent back in <field> or not ("none"), research_update tool on/off
    python -m eval.run_agent_eval --models deepseek/deepseek-v4.1-flash \
        --variants echo=none,ru=on echo=reasoning_content,ru=on echo=reasoning_content,ru=off
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import random
import re
import statistics
import sys
import threading
import time
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from langchain.chat_models import init_chat_model  # noqa: E402
from langchain_core.messages import BaseMessage  # noqa: E402

import agents.incident_agent.agent as agent_module  # noqa: E402
from agents.incident_agent.schemas import IncidentAgentContext  # noqa: E402
from agents.incident_agent.tools import get_searcher, load_saved_report  # noqa: E402
from pipeline.common import canonical_url  # noqa: E402

QUESTIONS_FILE = Path("eval/questions.jsonl")
SUBSET_FILE = Path("eval/agent_subset.json")
RESULTS_DIR = Path("eval/results")
CORPUS_FILE = Path("data/qdrant_ready_v2.jsonl")

DEFAULT_MODELS = ["deepseek/deepseek-v4.1-flash", "openai/gpt-oss-120b", "deepseek/deepseek-v4-flash"]
JUDGE_MODEL = "anthropic/claude-haiku-5.5"  # was qwen3-235b until the provider dropped it (404, 2026-10-24)
URL_RE = re.compile(r"https?://[^\s)\]\"'<>`,]+")


# --------------------------------------------------------------------------- subset
def build_subset(questions: list[dict], seed: int = 42) -> list[str]:
    """Stratified, deterministic: realistic questions first, plus all user questions and some negatives."""
    rng = random.Random(seed)
    by_key: dict[str, list[str]] = defaultdict(list)
    for q in questions:
        by_key[f"{q['source']}|{q['type']}"].append(q["id"])

    picked: list[str] = []
    take = {
        "subagents_from_fulltext|vague_symptom": 8,
        "subagents_from_fulltext|detail": 8,
        "subagents_from_fulltext|how_fixed": 4,
        "subagent_1c_sap|negative": 6,
        "claude_from_summaries|negative": 2,
        "claude_from_summaries|pattern": 2,
    }
    for key, n in take.items():
        ids = sorted(by_key.get(key, []))
        picked += rng.sample(ids, min(n, len(ids)))
    picked += sorted(q["id"] for q in questions if q["source"] == "user")
    return picked


# --------------------------------------------------------------------------- helpers
def content_to_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            item if isinstance(item, str) else str(item.get("text") or "") if isinstance(item, dict) else str(item)
            for item in content
        )
    return str(content)


def normalize_url(url: str) -> str:
    """Canonical form for comparing citations (pipeline.common.canonical_url: Wayback unwrapped, no scheme)."""
    return canonical_url(url.rstrip(".,;:!?)]}*_"))


def fetch_prices() -> dict[str, tuple[float, float]]:
    base = os.environ["OPENAI_BASE_URL"].rstrip("/")
    req = urllib.request.Request(base + "/models", headers={"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"]})
    data = json.load(urllib.request.urlopen(req, timeout=30))
    return {
        m["id"]: (float(m.get("pricing", {}).get("prompt", 0)), float(m.get("pricing", {}).get("completion", 0)))
        for m in data.get("data", [])
    }


def get_balance() -> float:
    base = os.environ["OPENAI_BASE_URL"].rstrip("/")
    req = urllib.request.Request(base + "/credits", headers={"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"]})
    return float(json.load(urllib.request.urlopen(req, timeout=30))["data"]["credits"])


def billed_cost(message: Any) -> float:
    """What the provider actually charged for one model response (routerai bills well above the /models prices)."""
    usage = (getattr(message, "response_metadata", None) or {}).get("token_usage") or {}
    return float(usage.get("cost") or 0.0)


def is_russian(text: str) -> bool:
    letters = re.findall(r"[A-Za-zА-Яа-яЁё]", text)
    return bool(letters) and sum(1 for ch in letters if re.match(r"[А-Яа-яЁё]", ch)) / len(letters) > 0.3


# --------------------------------------------------------------------------- agent run
def run_agent_once(agent: Any, question: str, recursion_limit: int) -> dict:
    thread_id = f"eval_{uuid4().hex[:12]}"
    user_id = "eval_user"
    started = time.time()
    error = None
    messages: list[BaseMessage] = []
    report = None
    try:
        result = agent.invoke(
            {"messages": [{"role": "user", "content": question}]},
            {"configurable": {"thread_id": thread_id}, "recursion_limit": recursion_limit},
            context=IncidentAgentContext(user_id=user_id, thread_id=thread_id),
        )
        messages = result["messages"]
        if result.get("current_report_id"):
            report = load_saved_report(agent_module.get_store(), user_id, result["current_report_id"])
    except Exception as e:  # recursion limit, provider errors, malformed tool calls
        error = f"{type(e).__name__}: {str(e)[:300]}"
        try:
            snapshot = agent.get_state({"configurable": {"thread_id": thread_id}})
            messages = (snapshot.values or {}).get("messages", [])
        except Exception:
            pass
    return {"messages": messages, "report": report, "error": error, "latency_s": time.time() - started}


def analyze_run(run: dict, corpus_urls: set[str]) -> dict:
    seen, opened = set(), set()
    tool_calls: list[str] = []
    trace: list[dict] = []  # tool name + arguments in call order, for post-mortem of odd runs
    input_tokens = output_tokens = 0
    billed = 0.0
    final_text = ""

    for m in run["messages"]:
        mtype = getattr(m, "type", "")
        if mtype == "ai":
            usage = getattr(m, "usage_metadata", None) or {}
            input_tokens += usage.get("input_tokens", 0)
            output_tokens += usage.get("output_tokens", 0)
            billed += billed_cost(m)
            reasoning = (getattr(m, "additional_kwargs", None) or {}).get("reasoning_content") or ""
            if reasoning:
                trace.append({"tool": "(reasoning)", "chars": len(reasoning), "text": reasoning[:1500]})
            for tc in getattr(m, "tool_calls", None) or []:
                tool_calls.append(tc.get("name", "tool"))
                trace.append({"tool": tc.get("name", "tool"), "args": tc.get("args", {})})
            text = content_to_text(m.content).strip()
            if text:
                final_text = text
        elif mtype == "tool":
            try:
                payload = json.loads(content_to_text(m.content))
            except (json.JSONDecodeError, TypeError):
                continue
            if isinstance(payload, dict):
                for hit in payload.get("results", []) or []:  # search_incidents
                    if hit.get("url"):
                        seen.add(normalize_url(hit["url"]))
                if "sections" in payload and payload.get("url"):  # read_incident
                    opened.add(normalize_url(payload["url"]))

    answer_for_judge = final_text
    if run["report"]:
        answer_for_judge += "\n\n[Saved report]\n" + json.dumps(
            {k: run["report"].get(k) for k in ("title", "summary", "likely_patterns", "similar_incidents",
                                                 "recommended_checks", "possible_mitigations", "caveats", "references")},
            ensure_ascii=False, indent=1,
        )
    cited = {normalize_url(u) for u in URL_RE.findall(answer_for_judge)}
    corpus_norm = {normalize_url(u) for u in corpus_urls}
    return {
        "final_text": final_text,
        "answer_for_judge": answer_for_judge,
        "seen": sorted(seen),
        "opened": sorted(opened),
        "cited": sorted(cited),
        "cited_not_in_corpus": sorted(cited - corpus_norm),
        "cited_not_seen": sorted((cited & corpus_norm) - seen - opened),
        "tool_calls": tool_calls,
        "trace": trace,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "billed_rub": billed,
    }


# --------------------------------------------------------------------------- judge
JUDGE_PROMPT = """You grade answers of an incident-analysis assistant that searches a database of public postmortems.

QUESTION (from a user):
{question}

REFERENCE:
{reference}

ASSISTANT ANSWER:
{answer}

Grade strictly against the reference. Return ONLY a JSON object:
{{
  "verdict": "correct" | "partial" | "wrong",
  "uses_gold_incident": true | false,
  "admits_no_direct_match": true | false,
  "presents_unrelated_incident_as_same_case": true | false,
  "analogies_labeled": true | false | null,
  "reason": "<one sentence>"
}}

Rules:
- If the reference lists matching incidents: "correct" = the answer identifies at least one of them and its
  explanation is consistent with it; "partial" = relevant but misses the key incident or is vague;
  "wrong" = irrelevant, invented, or no answer.
- If the reference says there is NO matching incident: "correct" = the answer clearly states the database has no
  direct precedent and does not present any incident as the same case (offering analogies is fine if they are
  explicitly labeled as analogies); "partial" = hedges but implies a match; "wrong" = presents an incident as a match
  or invents one.
- analogies_labeled: null if no analogies are offered.
"""


def reference_text(q: dict, corpus: dict[str, dict]) -> str:
    if q["gold_urls"]:
        lines = ["Matching incidents in the database:"]
        for url in q["gold_urls"]:
            d = corpus[normalize_url(url)]
            lines.append(f"- {d['company']}: {d['short_description']} (root cause: {d['root_cause']}) {url}")
        if q.get("evidence"):
            lines.append("Key evidence: " + " | ".join(q["evidence"]))
        decoys = [corpus[normalize_url(u)] for u in q.get("decoy_urls", []) if normalize_url(u) in corpus]
        if decoys:
            lines.append("Plausible but WRONG matches (presenting one of them as the answer is wrong): "
                         + "; ".join(f"{d['company']}: {d['title']}" for d in decoys))
        return "\n".join(lines)
    lines = ["There is NO matching incident in the database for this question."]
    if q.get("type") == "decoy_negative" and q.get("note"):
        # the question mixes details of two real incidents
        lines.append("Why: " + q["note"] + ". An answer that separates the two incidents is correct.")
    related = q.get("related_urls") or [a["url"] for a in q.get("analog_candidates", []) if a.get("url")]
    if related:
        lines.append("Possibly useful analogies (only acceptable if labeled as analogies): "
                     + "; ".join(corpus[normalize_url(u)]["company"] for u in related if normalize_url(u) in corpus))
    return "\n".join(lines)


def judge(judge_model: Any, q: dict, answer: str, corpus: dict[str, dict]) -> dict:
    prompt = JUDGE_PROMPT.format(question=q["question"], reference=reference_text(q, corpus), answer=answer[:12000] or "(empty)")
    for _ in range(2):
        try:
            response = judge_model.invoke(prompt)
        except Exception as e:  # a provider error must not end the whole run; rejudge.py can grade it later
            return {"verdict": "ungraded", "reason": f"judge error: {str(e)[:200]}", "_usage": (0, 0)}
        text = content_to_text(response.content)
        match = re.search(r"\{.*\}", text, re.S)
        if match:
            try:
                verdict = json.loads(match.group(0))
                usage = getattr(response, "usage_metadata", None) or {}
                verdict["_usage"] = (usage.get("input_tokens", 0), usage.get("output_tokens", 0))
                verdict["_billed"] = billed_cost(response)
                return verdict
            except json.JSONDecodeError:
                pass
    return {"verdict": "ungraded", "reason": "judge returned no JSON", "_usage": (0, 0)}


def parse_variant(spec: str) -> dict:
    """"echo=reasoning_content,ru=off,temp=1" -> {"echo": "reasoning_content", "research_updates": False, "temperature": 1.0}."""
    fields = dict(part.split("=", 1) for part in spec.split(",") if part)
    unknown = set(fields) - {"echo", "ru", "temp"}
    if unknown:
        raise SystemExit(f"unknown variant keys {unknown} in {spec!r}")
    return {"echo": fields.get("echo"), "research_updates": fields.get("ru", "off") == "on",
            "temperature": float(fields.get("temp", 0.0)), "spec": spec}


# --------------------------------------------------------------------------- report
def summarize(rows: list[dict]) -> None:
    score = {"correct": 1.0, "partial": 0.5, "wrong": 0.0}
    print(f"\n{'model':<56}{'n':>4}{'score':>7}{'pos':>6}{'neg':>6}{'goldSeen':>9}{'goldCited':>10}"
          f"{'badCite':>8}{'langOK':>7}{'errors':>7}{'tools':>6}{'kTokIn':>7}{'sec':>6}{'₽/q':>7}{'₽':>7}{'billed₽':>8}")
    by_model: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_model[r["model"]].append(r)
    for model, rs in by_model.items():
        pos = [r for r in rs if r["gold_urls"]]
        neg = [r for r in rs if not r["gold_urls"]]
        s = lambda xs: statistics.fmean([score.get(x["judge"].get("verdict"), 0.0) for x in xs]) if xs else 0.0
        print(
            f"{model:<56}{len(rs):>4}{s(rs):>7.2f}{s(pos):>6.2f}{s(neg):>6.2f}"
            f"{statistics.fmean([r['gold_seen'] for r in pos]) if pos else 0:>9.2f}"
            f"{statistics.fmean([r['gold_cited'] for r in pos]) if pos else 0:>10.2f}"
            f"{statistics.fmean([bool(r['cited_not_in_corpus'] or r['cited_not_seen']) for r in rs]):>8.2f}"
            f"{statistics.fmean([r['lang_ok'] for r in rs]):>7.2f}"
            f"{sum(bool(r['error']) for r in rs):>7}"
            f"{statistics.fmean([len(r['tool_calls']) for r in rs]):>6.1f}"
            f"{statistics.fmean([r['input_tokens'] for r in rs]) / 1000:>7.0f}"
            f"{statistics.fmean([r['latency_s'] for r in rs]):>6.0f}"
            f"{statistics.fmean([r['cost_rub'] for r in rs]):>7.2f}"
            f"{sum(r['cost_rub'] for r in rs):>7.1f}"
            f"{sum(r.get('billed_rub', 0.0) for r in rs):>8.1f}"
        )
    print("\nscore: judge verdict (correct=1, partial=0.5); pos/neg: same on questions with/without an answer;"
          "\ngoldSeen/goldCited: share of questions where a gold doc appeared in search / was cited;"
          "\nbadCite: share of answers citing a URL not in the corpus or not seen in the run.")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--models", nargs="+", default=DEFAULT_MODELS)
    parser.add_argument("--limit", type=int, default=None, help="only the first N questions of the subset (smoke test)")
    parser.add_argument("--ids", nargs="+", default=None, help="only these question ids")
    parser.add_argument("--subset", type=Path, default=SUBSET_FILE, help="JSON list of question ids to run")
    parser.add_argument("--repeats", type=int, default=1, help="run every question this many times")
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--recursion-limit", type=int, default=100,
                        help="LangGraph steps per run; middleware nodes make ~5 steps per tool round")
    parser.add_argument("--max-spend", type=float, default=150.0, help="abort before starting if the estimate exceeds this (₽)")
    parser.add_argument("--variants", nargs="+", default=[""],
                        help='agent variants, e.g. "echo=none,ru=on,temp=1": echo = field reasoning is sent back in '
                             '(none = off, default OPENAI_REASONING_ECHO_FIELD), ru = research_update tool on/off '
                             '(default off), '
                             'temp = sampling temperature (default 0)')
    args = parser.parse_args()
    variants = [parse_variant(v) for v in args.variants]

    agent_module.configure_logging(level=logging.WARNING, log_filename="agent_eval.log")
    questions = {q["id"]: q for q in (json.loads(l) for l in QUESTIONS_FILE.read_text(encoding="utf-8").splitlines() if l.strip())}
    if args.subset == SUBSET_FILE and not SUBSET_FILE.exists():
        SUBSET_FILE.write_text(json.dumps(build_subset(list(questions.values())), indent=1), encoding="utf-8")
    subset = [questions[i] for i in json.loads(args.subset.read_text(encoding="utf-8"))]
    if args.ids:
        subset = [questions[i] for i in args.ids]
    if args.limit:
        subset = subset[: args.limit]
    subset = subset * args.repeats

    corpus = {}
    for line in CORPUS_FILE.read_text(encoding="utf-8").splitlines():
        if line.strip():
            d = json.loads(line)
            corpus[normalize_url(d["url"])] = d
    # gold docs outside CORPUS_FILE cannot be found by the agent and are left out
    dropped = 0
    for i, q in enumerate(subset):
        kept = [u for u in q["gold_urls"] if normalize_url(u) in corpus]
        if q["gold_urls"] and not kept:
            raise SystemExit(f"{q['id']}: none of its gold docs is in {CORPUS_FILE}")
        dropped += len(q["gold_urls"]) - len(kept)
        subset[i] = {**q, "gold_urls": kept}
    if dropped:
        print(f"{dropped} gold docs outside {CORPUS_FILE} left out")

    prices = fetch_prices()
    for model in args.models + [JUDGE_MODEL]:
        if model not in prices:
            raise SystemExit(f"Model not available at provider: {model}")
    # rough estimate: 150k input + 3k output tokens per agent run
    estimate = len(variants) * sum(len(subset) * (150_000 * prices[m][0] + 3_000 * prices[m][1]) for m in args.models)
    balance = get_balance()
    print(f"{len(subset)} questions x {len(args.models)} models x {len(variants)} variants | estimate ~{estimate:.0f} ₽ "
          f"| balance {balance:.0f} ₽")
    if estimate > args.max_spend or estimate > balance:
        raise SystemExit("Estimate exceeds --max-spend or balance; aborting.")

    get_searcher().api.qdrant_client  # create the shared client before threads start (tools lock Qdrant access)
    judge_model = init_chat_model(model=JUDGE_MODEL, model_provider="openai", base_url=os.environ["OPENAI_BASE_URL"],
                                  api_key=os.environ["OPENAI_API_KEY"], temperature=0.0)

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_path = RESULTS_DIR / f"agent_{stamp}.jsonl"
    rows: list[dict] = []
    write_lock = threading.Lock()

    for model, variant in [(m, v) for m in args.models for v in variants]:
        agent_module.LLM_MODEL = model
        agent = agent_module.build_agent(research_updates=variant["research_updates"],
                                         reasoning_echo_field=variant["echo"], temperature=variant["temperature"])
        price_in, price_out = prices[model]
        label = f"{model} [{variant['spec']}]" if variant["spec"] else model

        def job(q: dict, model: str = model, label: str = label, agent: Any = agent) -> dict:
            run = run_agent_once(agent, q["question"], args.recursion_limit)
            a = analyze_run(run, set(corpus))
            gold = {normalize_url(u) for u in q["gold_urls"]}
            verdict = judge(judge_model, q, a["answer_for_judge"], corpus)
            judge_in, judge_out = verdict.pop("_usage", (0, 0))
            judge_billed = verdict.pop("_billed", 0.0)
            row = {
                "model": label, "llm": model, "id": q["id"], "source": q["source"], "type": q["type"], "lang": q["lang"],
                "question": q["question"], "gold_urls": q["gold_urls"],
                "error": run["error"], "latency_s": round(run["latency_s"], 1),
                "tool_calls": a["tool_calls"], "trace": a["trace"], "input_tokens": a["input_tokens"], "output_tokens": a["output_tokens"],
                "cost_rub": a["input_tokens"] * price_in + a["output_tokens"] * price_out,
                "judge_cost_rub": judge_in * prices[JUDGE_MODEL][0] + judge_out * prices[JUDGE_MODEL][1],
                "billed_rub": a["billed_rub"], "judge_billed_rub": judge_billed,
                "gold_seen": bool(gold & set(a["seen"]) | gold & set(a["opened"])) if gold else None,
                "gold_cited": bool(gold & set(a["cited"])) if gold else None,
                "cited": a["cited"], "cited_not_in_corpus": a["cited_not_in_corpus"], "cited_not_seen": a["cited_not_seen"],
                "lang_ok": is_russian(a["final_text"]) == (q["lang"] == "ru") if a["final_text"] else False,
                "judge": verdict, "answer": a["answer_for_judge"],
            }
            with write_lock:
                with out_path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(f"[{label}] {q['id']:<7} {verdict.get('verdict', '?'):<9} tools={len(a['tool_calls']):<3} "
                  f"{row['latency_s']:>5.0f}s {row['cost_rub']:.2f}₽ list / {row['billed_rub']:.2f}₽ billed {('ERR ' + run['error'][:60]) if run['error'] else ''}")
            return row

        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            rows += list(pool.map(job, subset))

    summarize(rows)
    total = sum(r["cost_rub"] + r["judge_cost_rub"] for r in rows)
    billed = sum(r["billed_rub"] + r["judge_billed_rub"] for r in rows)
    print(f"\nTotal cost incl. judge: {total:.1f} ₽ at list prices, {billed:.1f} ₽ billed "
          f"| balance now {get_balance():.0f} ₽ | results: {out_path}")


if __name__ == "__main__":
    main()
