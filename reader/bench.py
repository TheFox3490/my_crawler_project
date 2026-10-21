"""
Quality benchmark: reader output vs the old LLM-made markdown (parsed_danluu/danluu_postmortems_qdrant_ready.jsonl,
field markdown_content, 156 unique pages).

Metric (the step-2 comparison, data/extract_vs_llm.json): bags of lowercase words of 4+ latin letters;
  coverage = |old ∩ new| / |old|   share of the reference text that the reader also returns
  extra    = 1 - |old ∩ new| / |new| share of the reader's text the reference does not have (boilerplate or
                                     content the LLM dropped)
Reported: median coverage, docs with coverage < 0.8, mean extra. A page the reader cannot fetch counts as
coverage 0.

Two sources of HTML:
  live (default)       read_url(engine="auto") on every URL, through the disk cache
  --docs-dir DIR       the pipeline's saved pages (DIR/<doc_id>/raw.html + meta.json, read-only): same input as
                       pipeline/extract.py, so this isolates extraction; DIR/<doc_id>/content.md is scored too as
                       the pipeline baseline

    python -m reader.bench
    python -m reader.bench --baseline-dir ../data/docs        # live, plus the pipeline's content.md scored
    python -m reader.bench --docs-dir ../data/docs --out bench.json
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import re
import statistics
import sys
from collections import Counter
from pathlib import Path

REFERENCE = Path("parsed_danluu/danluu_postmortems_qdrant_ready.jsonl")
PDF_MARKER = "<!-- source:pdf -->"  # how pipeline/fetch.py stores a PDF's text in raw.html
WORD = re.compile(r"[a-z]{4,}")


def original_url(url: str) -> str:
    m = re.match(r"^https?://web\.archive\.org/web/\d+[a-z_]*/(.+)$", url.strip(), re.I)
    if not m:
        return url.strip()
    return m.group(1) if re.match(r"^https?://", m.group(1)) else "http://" + m.group(1)


def canonical_url(url: str) -> str:
    """Same key as pipeline/common.py: no scheme, www, fragment or trailing slash; Wayback unwrapped."""
    url = original_url(url)
    url = re.sub(r"^https?://(www\.)?", "", url.split("#")[0], flags=re.I)
    return url.rstrip("/").lower()


def doc_id_for(url: str) -> str:
    return hashlib.sha1(canonical_url(url).encode("utf-8")).hexdigest()[:12]


def score(old: str, new: str) -> dict:
    o, n = Counter(WORD.findall(old.lower())), Counter(WORD.findall(new.lower()))
    common = sum((o & n).values())
    old_n, new_n = sum(o.values()), sum(n.values())
    return {"cov": common / old_n if old_n else 0.0, "extra": 1 - common / new_n if new_n else 0.0,
            "ratio": new_n / old_n if old_n else 0.0}


def summary(scores: list[dict]) -> dict:
    covs = [s["cov"] for s in scores]
    return {"docs": len(scores), "median_cov": round(statistics.median(covs), 4),
            "docs_cov_lt_0.8": sum(c < 0.8 for c in covs),
            "mean_extra": round(statistics.mean(s["extra"] for s in scores), 4)}


def load_reference() -> dict[str, dict]:
    ref = {}
    for line in REFERENCE.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            ref.setdefault(doc_id_for(row["url"]), {"url": row["url"], "markdown": row["markdown_content"] or ""})
    return ref


def from_saved(doc_dir: Path, url: str) -> tuple[str, str, str]:
    """(markdown, mode, method) from a pipeline raw.html, extracted by the reader."""
    from lxml import html as lh

    from reader.extract import extract
    from reader.fetch import Page

    meta = json.loads((doc_dir / "meta.json").read_text(encoding="utf-8"))
    raw = (doc_dir / "raw.html").read_text(encoding="utf-8")
    if raw.startswith(PDF_MARKER):
        tree = lh.fromstring(raw.replace(PDF_MARKER, ""))
        paragraphs = [re.sub(r"[ \t]+", " ", p.text_content()).strip() for p in tree.xpath("//p")]
        return "\n\n".join(p for p in paragraphs if p), "pdf", meta.get("method", "")
    # like pipeline/extract.py, key domain rules on the seed URL (Wayback pages have another final URL)
    ex = extract(Page(url, url, "static", meta.get("status"), html=raw))
    return ex.markdown, ex.mode, meta.get("method", "")


async def run_live(ref: dict[str, dict], concurrency: int, refresh: bool) -> dict[str, dict]:
    from reader.core import Reader

    out: dict[str, dict] = {}
    sem = asyncio.Semaphore(concurrency)
    async with Reader(concurrency=concurrency) as reader:
        async def one(doc_id: str, url: str) -> None:
            async with sem:
                try:
                    r = await reader.read(url, refresh=refresh)
                except Exception as e:  # a bench run should survive one bad page
                    out[doc_id] = {"markdown": "", "engine": "error", "ok": False, "reasons": [repr(e)[:200]]}
                    return
            v = r["validation"]
            out[doc_id] = {"markdown": r["markdown"], "engine": r["engine_used"], "ok": v["ok"],
                           "reasons": v["reasons"], "mode": v["mode"], "browser_reason": v["browser_reason"]}
            print(f"{'OK ' if v['ok'] else 'BAD'} {r['engine_used']:<7} {len(r['markdown']):>6}ch {url[:90]}",
                  file=sys.stderr)

        # Wayback links in the reference are read at their original address: the reader has no archive fallback
        await asyncio.gather(*(one(i, original_url(d["url"])) for i, d in ref.items()))
    return out


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--docs-dir", type=Path, help="pipeline data/docs: score saved pages instead of fetching live")
    p.add_argument("--baseline-dir", type=Path, help="live mode: also score the pipeline's content.md from this data/docs")
    p.add_argument("--concurrency", type=int, default=6)
    p.add_argument("--refresh", action="store_true", help="live mode: bypass the cache")
    p.add_argument("--out", type=Path, help="per-document results as JSON")
    a = p.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    ref = load_reference()
    rows, baseline = [], []
    if a.docs_dir:
        for doc_id, d in ref.items():
            doc_dir = a.docs_dir / doc_id
            row = {"id": doc_id, "url": d["url"]}
            if (doc_dir / "raw.html").exists() and (doc_dir / "meta.json").exists():
                md, mode, method = from_saved(doc_dir, d["url"])
                row.update(mode=mode, method=method)
            else:
                md = ""
                row.update(mode="missing")
            row.update(score(d["markdown"], md), chars=len(md))
            rows.append(row)
    else:
        with contextlib.redirect_stdout(sys.stderr):
            live = asyncio.run(run_live(ref, a.concurrency, a.refresh))
        for doc_id, d in ref.items():
            r = live[doc_id]
            rows.append({"id": doc_id, "url": d["url"], **{k: v for k, v in r.items() if k != "markdown"},
                         **score(d["markdown"], r["markdown"]), "chars": len(r["markdown"])})

    baseline_dir = a.docs_dir or a.baseline_dir
    if baseline_dir:
        for doc_id, d in ref.items():
            content = baseline_dir / doc_id / "content.md"
            pipe = content.read_text(encoding="utf-8") if content.exists() else ""
            baseline.append({"id": doc_id, **score(d["markdown"], pipe)})

    result = {"source": str(a.docs_dir) if a.docs_dir else "live", "reader": summary(rows)}
    if baseline:
        result["pipeline_extract"] = summary(baseline)
        by_id = {b["id"]: b for b in baseline}
        result["reader_minus_pipeline"] = {
            "better_by_0.05": sum(r["cov"] > by_id[r["id"]]["cov"] + 0.05 for r in rows),
            "worse_by_0.05": sum(r["cov"] < by_id[r["id"]]["cov"] - 0.05 for r in rows)}
    if not a.docs_dir:
        result["engines"] = dict(Counter(r["engine"] for r in rows))
        result["failed_validation"] = sum(not r["ok"] for r in rows)
    print(json.dumps(result, indent=1))
    worst = sorted(rows, key=lambda r: r["cov"])[:10]
    print("lowest coverage:")
    for r in worst:
        print(f"  {r['cov']:.2f} extra={r['extra']:.2f} {r.get('engine') or r.get('method')} {r['url'][:90]}")
    if a.out:
        a.out.write_text(json.dumps({"summary": result, "docs": rows, "pipeline_docs": baseline},
                                    ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
