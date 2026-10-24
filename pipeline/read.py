"""
Stage 2: seeds -> data/docs/<doc_id>/{raw.html|raw.pdf, content.md, meta.json, extract.json} via the reader.

The reader (reader/) does fetching (static HTTP, headless browser when the page needs JS), validation and
extraction. This stage keeps only what is specific to the corpus:
  - order of sources: live page -> Wayback Machine (snapshot from the list, then CDX) -> vetted legacy HTML
  - Wayback rate limiting (HTTP 429) and an optional proxy for web.archive.org only
  - the per-document storage layout read by enrich.py and build_index.py

Modes:
    python -m pipeline.read                      # fetch seeds without an ok meta.json
    python -m pipeline.read --from-saved         # re-extract every saved raw page, no network
    python -m pipeline.read --wayback-proxy socks5://127.0.0.1:1081   # Wayback through `ssh -N -D 1081 srv`
"""
from __future__ import annotations

import argparse
import asyncio
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402

from pipeline.common import SEEDS_FILE, canonical_url, doc_dir, read_json, read_jsonl, write_json  # noqa: E402
from reader import Reader, read_html  # noqa: E402

LEGACY_HTML_FILE = Path("data/legacy/danluu_stage4_html.jsonl")  # vetted HTML saved by the v1 pipeline
LEGACY_PDF_MARKER = "<!-- source:pdf -->"  # PDFs saved by the old fetch stage as text wrapped in HTML
ENGINE_TO_METHOD = {"static": "http", "browser": "browser"}
WAYBACK_RE = re.compile(r"^https?://web\.archive\.org/web/(\d+)[a-z_]*/(.+)$")
SEED_FIELDS = ("doc_id", "url", "wayback_url", "name", "title", "description", "category", "date_hint",
               "sources", "secondary")


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_legacy_html() -> dict[str, str]:
    """
    cleaned_html from the old crawl, by canonical URL: last resort when live and Wayback both fail.
    Pages the old relevance stage rejected are excluded: those were mostly homepages or listings captured
    instead of the article, which pass size-based validation.
    """
    legacy = {}
    for row in read_jsonl(LEGACY_HTML_FILE):
        assessment = ((row.get("stage4") or {}).get("assessment")) or {}
        if row.get("crawl_success") and row.get("cleaned_html") and assessment.get("is_relevant") is not False:
            legacy.setdefault(canonical_url(row["url"]), row["cleaned_html"])
    return legacy


class WaybackLimiter:
    """Wayback rate-limits hard (HTTP 429): one request at a time, a pause between them, back off on 429."""

    def __init__(self, min_interval: float = 4.0, backoff: float = 60.0, retries: int = 3) -> None:
        self.lock = asyncio.Lock()
        self.min_interval, self.backoff, self.retries = min_interval, backoff, retries
        self.last = 0.0

    async def _pace(self) -> None:
        wait = self.last + self.min_interval - asyncio.get_running_loop().time()
        if wait > 0:
            await asyncio.sleep(wait)

    async def get(self, client: httpx.AsyncClient, url: str, **kwargs) -> httpx.Response:
        async with self.lock:
            for attempt in range(self.retries + 1):
                await self._pace()
                try:
                    r = await client.get(url, **kwargs)
                finally:
                    self.last = asyncio.get_running_loop().time()
                if r.status_code != 429 or attempt == self.retries:
                    return r
                await asyncio.sleep(self.backoff * (attempt + 1))
            return r

    async def read(self, reader: Reader, url: str) -> dict:
        async with self.lock:
            for attempt in range(self.retries + 1):
                await self._pace()
                try:
                    result = await reader.read(url, engine="static", refresh=True, include_raw=True)
                finally:
                    self.last = asyncio.get_running_loop().time()
                if "http_429" not in result["validation"]["reasons"] or attempt == self.retries:
                    return result
                await asyncio.sleep(self.backoff * (attempt + 1))
            return result


async def wayback_snapshots(limiter: WaybackLimiter, client: httpx.AsyncClient, url: str) -> list[str]:
    """Timestamps of successful captures: latest first, then earliest."""
    cdx = ("https://web.archive.org/cdx/search/cdx?url=" + quote(url, safe="")
           + "&output=json&filter=statuscode:200&fl=timestamp&collapse=digest")
    try:
        r = await limiter.get(client, cdx, timeout=60)
        stamps = [row[0] for row in (r.json()[1:] if r.status_code == 200 and r.text.strip() else [])]
    except Exception:
        return []
    return list(dict.fromkeys([stamps[-1], stamps[0]])) if stamps else []


def save(seed: dict, result: dict, method: str, snapshot: str | None, attempts: list[dict], fetched_at: str) -> dict:
    out = doc_dir(seed["doc_id"])
    out.mkdir(parents=True, exist_ok=True)
    raw = result.get("raw") or {}
    if raw.get("pdf"):
        (out / "raw.pdf").write_bytes(raw["pdf"])
        (out / "raw.html").unlink(missing_ok=True)
    elif raw.get("html"):
        (out / "raw.html").write_text(raw["html"], encoding="utf-8")
    v = result["validation"]
    markdown = result["markdown"].strip()
    if v["ok"]:
        (out / "content.md").write_text(markdown + "\n", encoding="utf-8")
    meta = {
        **{k: seed.get(k) for k in SEED_FIELDS},
        "final_url": result.get("final_url"), "status": raw.get("status"), "method": method,
        "wayback_snapshot": snapshot, "fetched_at": fetched_at,
        "validation": {"ok": v["ok"], "reasons": v["reasons"], "text_chars": v["text_chars"], "title": result.get("title")},
        "attempts": attempts,
    }
    write_json(out / "meta.json", meta)
    write_json(out / "extract.json", {"method": "reader", "mode": v.get("mode"), "rule": v.get("rule"),
                                      "signals": v.get("signals"), "chars": len(markdown),
                                      "headings": len(re.findall(r"(?m)^#{1,6} ", markdown))})
    return meta


def summarize_attempt(method: str, url: str, result: dict, snapshot: str | None = None) -> dict:
    v = result["validation"]
    return {"method": method, "url": url, "final_url": result.get("final_url"), "snapshot": snapshot,
            "ok": v["ok"], "reasons": v["reasons"], "text_chars": v["text_chars"], "rule": v.get("rule"),
            "browser_reason": v.get("browser_reason")}


async def fetch_one(seed: dict, live: Reader, wayback: Reader | None, wb_client: httpx.AsyncClient | None,
                    limiter: WaybackLimiter, legacy: dict[str, str]) -> dict:
    attempts: list[dict] = []
    candidates: list[tuple[dict, str, str | None]] = []

    def consider(result: dict, method: str, url: str, snapshot: str | None = None) -> bool:
        attempts.append(summarize_attempt(method, url, result, snapshot))
        candidates.append((result, method, snapshot))
        return result["validation"]["ok"]

    listed_only_wayback = seed.get("wayback_url") and all("web.archive.org" in u for u in seed["listed_urls"])
    ok = False
    if not listed_only_wayback:
        r = await live.read(seed["url"], include_raw=True, refresh=True)
        ok = consider(r, ENGINE_TO_METHOD.get(r["engine_used"], r["engine_used"]), seed["url"])
    if not ok and wayback is not None:
        snaps = []
        m = WAYBACK_RE.match(seed.get("wayback_url") or "")
        if m:
            snaps.append(m.group(1))
        snaps += [ts for ts in await wayback_snapshots(limiter, wb_client, seed["url"]) if ts not in snaps]
        for ts in snaps:
            snap = f"https://web.archive.org/web/{ts}id_/{seed['url']}"
            if consider(await limiter.read(wayback, snap), "wayback", snap, ts):
                ok = True
                break
    if not ok and canonical_url(seed["url"]) in legacy:
        r = read_html(legacy[canonical_url(seed["url"])], url=seed["url"], status=200)
        ok = consider(r, "legacy", "legacy:cleaned_html")
    if not candidates:
        attempts.append({"method": "none", "ok": False, "reasons": ["no_attempt_possible"]})
        meta = {**{k: seed.get(k) for k in SEED_FIELDS}, "method": "none", "fetched_at": now(),
                "validation": {"ok": False, "reasons": ["no_attempt_possible"], "text_chars": 0}, "attempts": attempts}
        write_json(doc_dir(seed["doc_id"]) / "meta.json", meta)
        return meta
    # passing beats failing, then more text
    result, method, snapshot = max(candidates, key=lambda c: (c[0]["validation"]["ok"], c[0]["validation"]["text_chars"]))
    return save(seed, result, method, snapshot, attempts, now())


def reextract_saved(doc: Path) -> dict | None:
    """Re-run extraction on the stored raw page; keeps fetch provenance (method, attempts) from meta.json."""
    meta = read_json(doc / "meta.json")
    if not meta:
        return None
    if (doc / "raw.pdf").exists():
        content, content_type = (doc / "raw.pdf").read_bytes(), "application/pdf"
    elif (doc / "raw.html").exists():
        content, content_type = (doc / "raw.html").read_text(encoding="utf-8").replace(LEGACY_PDF_MARKER, ""), None
    else:
        return None
    if not meta.get("validation", {}).get("ok"):
        return meta  # nothing usable was saved; a refetch is needed, not a re-extraction
    # Wayback pages keep the snapshot address so domain rules are picked by the archived page
    url = next((a.get("url") for a in meta.get("attempts", []) if a.get("method") == "wayback" and a.get("ok")), None) \
        if meta.get("method") == "wayback" else None
    result = read_html(content, url=url or meta["url"], content_type=content_type, status=meta.get("status") or 200)
    result["raw"] = None  # stored page is unchanged
    seed = {k: meta.get(k) for k in SEED_FIELDS}
    return save(seed, result, meta["method"], meta.get("wayback_snapshot"), meta.get("attempts", []), meta.get("fetched_at") or now())


async def main_async(args: argparse.Namespace) -> None:
    seeds = [s for s in read_jsonl(SEEDS_FILE) if not s.get("skip")]
    if args.only:
        seeds = [s for s in seeds if s["doc_id"] in args.only]
    todo = [s for s in seeds if args.force or not (read_json(doc_dir(s["doc_id"]) / "meta.json") or {}).get("validation", {}).get("ok")]
    legacy = load_legacy_html()
    limiter = WaybackLimiter()
    sem = asyncio.Semaphore(args.concurrency)
    async with Reader(cache=False) as live, \
            httpx.AsyncClient(follow_redirects=True, timeout=60, proxy=args.wayback_proxy,
                              trust_env=args.wayback_proxy is None) as wb_client:
        try:
            wayback_ok = (await wb_client.get("https://web.archive.org/", timeout=15)).status_code < 500
        except Exception:
            wayback_ok = False
        print(f"{len(todo)}/{len(seeds)} seeds to fetch | Wayback reachable: {wayback_ok} | legacy pages: {len(legacy)}")
        async with Reader(cache=False, proxy=args.wayback_proxy) as wayback:

            async def guarded(seed: dict) -> dict:
                async with sem:
                    meta = await fetch_one(seed, live, wayback if wayback_ok else None, wb_client, limiter, legacy)
                    v = meta["validation"]
                    print(f"{'OK ' if v['ok'] else 'BAD'} {meta['method']:<8} {seed['doc_id']} {v.get('text_chars', 0):>6}ch "
                          f"{','.join(v['reasons']) or '-':<28} {seed['url'][:80]}", flush=True)
                    return meta

            metas = await asyncio.gather(*(guarded(s) for s in todo))
    report([m for m in metas if m])


def report(metas: list[dict]) -> None:
    ok = [m for m in metas if m["validation"]["ok"]]
    print(f"\n{len(ok)}/{len(metas)} documents passed validation")
    print("method:", dict(Counter(m["method"] for m in ok)))
    print("failure reasons:", dict(Counter(r for m in metas if not m["validation"]["ok"] for r in m["validation"]["reasons"])))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--from-saved", action="store_true", help="re-extract saved raw pages, no network")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--only", nargs="+")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--wayback-proxy", default=None,
                        help="proxy for web.archive.org only, e.g. socks5://127.0.0.1:1081 from `ssh -N -D 1081 srv`")
    args = parser.parse_args()
    if args.from_saved:
        from pipeline.common import DOCS_DIR

        metas = [m for d in sorted(DOCS_DIR.iterdir()) if (not args.only or d.name in args.only)
                 for m in [reextract_saved(d)] if m]
        report(metas)
        return
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
