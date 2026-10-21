"""
Stage 2: fetch every seed into data/docs/<doc_id>/ with deterministic validation and fallbacks.

Attempt order per seed (stops at the first page that passes validation):
  1. live page over plain HTTP (httpx, redirects followed)
  2. live page in a headless browser (Crawl4AI) - only when HTTP looked like a JS/challenge problem
  3. Wayback Machine: latest successful (HTTP 200) snapshot from the CDX API, fetched in raw "id_" mode;
     if that snapshot fails validation, the earliest successful one
Seeds listed in the README only via Wayback start at step 3.

Validation (no LLM): HTTP status, soft-404 wording, bot challenges, parked domains, redirect to a homepage,
and too little extractable text. Every attempt and its verdict is recorded in meta.json.

Outputs per document:
  raw.html   - the HTML that passed (or the last attempt, if none passed)
  meta.json  - seed fields, final URL, method, attempts, validation

Usage:
    python -m pipeline.fetch                 # all seeds without an ok meta.json
    python -m pipeline.fetch --force         # refetch everything
    python -m pipeline.fetch --only <doc_id> # one document
"""
from __future__ import annotations

import argparse
import asyncio
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402
import trafilatura  # noqa: E402

from pipeline.common import SEEDS_FILE, doc_dir, read_json, read_jsonl, write_json  # noqa: E402

USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
MIN_TEXT_CHARS = 600
# sites whose article body is rendered by JavaScript; plain HTTP returns only the sidebar, which passes validation
BROWSER_FIRST = {"googleblog.blogspot.com"}

SOFT_404 = re.compile(r"\b(404|page not found|not found|no longer available|does(?: not|n't) exist|"
                      r"page (?:you|you're) (?:are )?looking for|article not found)\b", re.I)
CHALLENGE = re.compile(r"just a moment\.\.\.|attention required|cf-browser-verification|cf_chl_|"
                       r"enable javascript and cookies|checking your browser|captcha", re.I)
PARKED = re.compile(r"domain (?:is )?for sale|buy this domain|this domain (?:may be|is) for sale|"
                    r"parked (?:free|domain)|hugedomains|sedoparking|dan\.com", re.I)
JS_REQUIRED = re.compile(r"enable javascript|requires javascript|you need to enable javascript", re.I)


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def page_title(html: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    return re.sub(r"\s+", " ", m.group(1)).strip()[:200] if m else ""


def path_depth(url: str) -> int:
    return len([p for p in urlparse(url).path.split("/") if p])


def validate(requested_url: str, final_url: str, status: int | None, html: str) -> dict:
    """Returns {"ok": bool, "reasons": [...], "text_chars": int, "title": str}."""
    reasons = []
    title = page_title(html)
    text = trafilatura.extract(html, favor_recall=True) or ""
    head = f"{title}\n{text[:400]}"

    if status is None or status >= 400:
        reasons.append(f"http_{status}")
    if CHALLENGE.search(title) or (len(text) < MIN_TEXT_CHARS and CHALLENGE.search(html[:20000])):
        reasons.append("bot_challenge")
    if PARKED.search(head):
        reasons.append("parked_domain")
    if len(text) < 1500 and SOFT_404.search(title or text[:300]):
        reasons.append("soft_404")
    if path_depth(requested_url) >= 1 and path_depth(final_url) == 0 and urlparse(requested_url).query == "":
        reasons.append("redirect_to_homepage")
    if len(text) < MIN_TEXT_CHARS:
        reasons.append("too_little_text" + ("_js" if JS_REQUIRED.search(html[:50000]) else ""))
    return {"ok": not reasons, "reasons": reasons, "text_chars": len(text), "title": title}


async def fetch_http(client: httpx.AsyncClient, url: str, retries: int = 2) -> tuple[str, int | None, str, str | None]:
    """Returns (final_url, status, html, error). Retries transient network errors."""
    error = None
    for attempt in range(retries + 1):
        try:
            r = await client.get(url)
            return str(r.url), r.status_code, response_to_html(r), None
        except (httpx.TransportError, httpx.TimeoutException) as e:
            error = f"{type(e).__name__}: {str(e)[:200]}"
            await asyncio.sleep(2 * (attempt + 1))
        except Exception as e:
            return url, None, "", f"{type(e).__name__}: {str(e)[:200]}"
    return url, None, "", error


LEGACY_HTML_FILE = Path("parsed_danluu/danluu_postmortems_stage4.jsonl")


def load_legacy_html() -> dict[str, str]:
    """
    cleaned_html from the old crawl, keyed by canonical URL: last resort when live and Wayback both fail.
    Pages the old relevance stage rejected are excluded: those were mostly homepages or listings captured
    instead of the article, which pass size-based validation.
    """
    from pipeline.common import canonical_url

    legacy = {}
    for row in read_jsonl(LEGACY_HTML_FILE):
        assessment = ((row.get("stage4") or {}).get("assessment")) or {}
        if row.get("crawl_success") and row.get("cleaned_html") and assessment.get("is_relevant") is not False:
            legacy.setdefault(canonical_url(row["url"]), row["cleaned_html"])
    return legacy


PDF_MARKER = "<!-- source:pdf -->"


def pdf_to_html(data: bytes) -> str:
    """Text layer of a PDF wrapped in minimal HTML, so validation and extraction treat it like a page."""
    import html as html_lib
    import io

    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    title = (reader.metadata or {}).get("/Title") or ""
    pages = []
    for page in reader.pages:
        text = page.extract_text() or ""
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
        pages.append("".join(f"<p>{html_lib.escape(p)}</p>" for p in paragraphs))
    return (f"{PDF_MARKER}<html><head><title>{html_lib.escape(str(title))}</title></head>"
            f"<body><article>{''.join(pages)}</article></body></html>")


def response_to_html(r: httpx.Response) -> str:
    if "application/pdf" in r.headers.get("content-type", "") or r.content[:5] == b"%PDF-":
        try:
            return pdf_to_html(r.content)
        except Exception:
            return ""
    return r.text


async def from_legacy(html: str | None, url: str) -> tuple[str, int | None, str, str | None]:
    return (url, 200, html, None) if html else (url, None, "", "not in legacy crawl")


class Browser:
    """Lazy Crawl4AI browser, used only for pages that need JavaScript or hit a challenge."""

    def __init__(self) -> None:
        self._crawler = None
        self._lock = asyncio.Lock()

    async def fetch(self, url: str) -> tuple[str, int | None, str, str | None]:
        from crawl4ai import AsyncWebCrawler, BrowserConfig, CacheMode, CrawlerRunConfig

        async with self._lock:  # one page at a time; the browser is the slow, fragile path
            if self._crawler is None:
                self._crawler = AsyncWebCrawler(config=BrowserConfig(headless=True, verbose=False))
                await self._crawler.start()
            cfg = CrawlerRunConfig(cache_mode=CacheMode.BYPASS, wait_until="domcontentloaded",
                                   page_timeout=60000, delay_before_return_html=3.0, verbose=False)
            try:
                r = await self._crawler.arun(url=url, config=cfg)
                final = getattr(r, "redirected_url", None) or url
                return final, getattr(r, "status_code", None), r.html or "", None if r.success else r.error_message
            except Exception as e:
                return url, None, "", f"{type(e).__name__}: {str(e)[:200]}"

    async def close(self) -> None:
        if self._crawler is not None:
            await self._crawler.close()


class WaybackLimiter:
    """Wayback rate-limits hard (HTTP 429): one request at a time, a pause between them, back off on 429."""

    def __init__(self, min_interval: float = 4.0, backoff: float = 60.0, retries: int = 3) -> None:
        self.lock = asyncio.Lock()
        self.min_interval, self.backoff, self.retries = min_interval, backoff, retries
        self.last = 0.0

    async def get(self, client: httpx.AsyncClient, url: str, **kwargs) -> httpx.Response:
        async with self.lock:
            for attempt in range(self.retries + 1):
                wait = self.last + self.min_interval - asyncio.get_running_loop().time()
                if wait > 0:
                    await asyncio.sleep(wait)
                try:
                    r = await client.get(url, **kwargs)
                finally:
                    self.last = asyncio.get_running_loop().time()
                if r.status_code != 429 or attempt == self.retries:
                    return r
                await asyncio.sleep(self.backoff * (attempt + 1))
            return r


WAYBACK_LIMITER = WaybackLimiter()


async def fetch_wayback(client: httpx.AsyncClient, url: str) -> tuple[str, int | None, str, str | None]:
    try:
        r = await WAYBACK_LIMITER.get(client, url)
        return str(r.url), r.status_code, response_to_html(r), None
    except Exception as e:
        return url, None, "", f"{type(e).__name__}: {str(e)[:200]}"


async def wayback_snapshots(client: httpx.AsyncClient, url: str) -> list[str]:
    """Timestamps of successful captures: latest first, then earliest."""
    cdx = ("https://web.archive.org/cdx/search/cdx?url=" + quote(url, safe="")
           + "&output=json&filter=statuscode:200&fl=timestamp&collapse=digest")
    try:
        r = await WAYBACK_LIMITER.get(client, cdx, timeout=60)
        rows = r.json()[1:] if r.status_code == 200 and r.text.strip() else []
    except Exception:
        return []
    stamps = [row[0] for row in rows]
    if not stamps:
        return []
    return list(dict.fromkeys([stamps[-1], stamps[0]]))


async def process(seed: dict, client: httpx.AsyncClient, browser: Browser, force: bool, upgrade_legacy: bool) -> dict:
    out = doc_dir(seed["doc_id"])
    meta = read_json(out / "meta.json")
    if meta and meta.get("validation", {}).get("ok") and not force:
        if not (upgrade_legacy and meta.get("method") == "legacy" and WAYBACK_OK):
            return meta

    attempts: list[dict] = []
    best: tuple[str, int | None, str, dict, str, str | None] | None = None

    async def attempt(method: str, fetch_url: str, coro, snapshot: str | None = None) -> bool:
        nonlocal best
        final, status, html, error = await coro
        check_url = seed["url"] if method == "wayback" else final
        v = validate(seed["url"], check_url, status, html) if html else {
            "ok": False, "reasons": [f"fetch_error: {error}" if error else f"http_{status}_empty_body"],
            "text_chars": 0, "title": ""}
        attempts.append({"method": method, "url": fetch_url, "final_url": final, "status": status,
                         "error": error, "snapshot": snapshot, **v})
        if best is None or v["ok"] or v["text_chars"] > best[3]["text_chars"]:
            best = (final, status, html, v, method, snapshot)
        return v["ok"]

    listed_only_wayback = seed.get("wayback_url") and all("web.archive.org" in u for u in seed["listed_urls"])
    ok = False
    if not listed_only_wayback and urlparse(seed["url"]).netloc.lower() in BROWSER_FIRST:
        ok = await attempt("browser", seed["url"], browser.fetch(seed["url"]))
    elif not listed_only_wayback:
        ok = await attempt("http", seed["url"], fetch_http(client, seed["url"]))
        last = attempts[-1]["reasons"]
        if not ok and any(r.startswith(("bot_challenge", "too_little_text")) or r == "http_403" for r in last):
            ok = await attempt("browser", seed["url"], browser.fetch(seed["url"]))
    if not ok and not WAYBACK_OK:
        attempts.append({"method": "wayback", "skipped": "web.archive.org unreachable from this network"})
    if not ok and WAYBACK_OK and seed.get("wayback_url"):
        # the snapshot the list author chose, in raw mode
        m = re.match(r"^https?://web\.archive\.org/web/(\d+)[a-z_]*/(.+)$", seed["wayback_url"])
        if m:
            snap = f"https://web.archive.org/web/{m.group(1)}id_/{m.group(2)}"
            ok = await attempt("wayback", snap, fetch_wayback(WAYBACK_CLIENT, snap), snapshot=m.group(1))
    if not ok and WAYBACK_OK:
        for ts in await wayback_snapshots(WAYBACK_CLIENT, seed["url"]):
            snap = f"https://web.archive.org/web/{ts}id_/{seed['url']}"
            if await attempt("wayback", snap, fetch_wayback(WAYBACK_CLIENT, snap), snapshot=ts):
                ok = True
                break
    if not ok and LEGACY:
        from pipeline.common import canonical_url

        legacy_html = LEGACY.get(canonical_url(seed["url"]))
        if legacy_html:
            ok = await attempt("legacy", "legacy:cleaned_html", from_legacy(legacy_html, seed["url"]))

    if best is None:
        best = (seed["url"], None, "", {"ok": False, "reasons": ["no_attempt_possible"], "text_chars": 0, "title": ""},
                "none", None)
    final, status, html, v, method, snapshot = best
    meta = {
        **{k: seed[k] for k in ("doc_id", "url", "wayback_url", "name", "title", "description", "category",
                                "date_hint", "sources", "secondary")},
        "final_url": final, "status": status, "method": method, "wayback_snapshot": snapshot,
        "fetched_at": now(), "validation": v, "attempts": attempts,
    }
    out.mkdir(parents=True, exist_ok=True)
    (out / "raw.html").write_text(html, encoding="utf-8")
    write_json(out / "meta.json", meta)
    print(f"{'OK ' if v['ok'] else 'BAD'} {method:<8} {seed['doc_id']} {v['text_chars']:>6}ch "
          f"{','.join(v['reasons']) or '-':<28} {seed['url'][:80]}")
    return meta


LEGACY: dict[str, str] = {}
WAYBACK_OK = True
WAYBACK_CLIENT: httpx.AsyncClient | None = None  # may go through a separate proxy (see --wayback-proxy)


async def wayback_reachable(client: httpx.AsyncClient) -> bool:
    try:
        r = await client.get("https://web.archive.org/", timeout=15)
        return r.status_code < 500
    except Exception:
        return False


async def main_async(args: argparse.Namespace) -> None:
    global WAYBACK_OK, WAYBACK_CLIENT
    LEGACY.update(load_legacy_html())
    seeds = [s for s in read_jsonl(SEEDS_FILE) if not s.get("skip")]
    if args.only:
        seeds = [s for s in seeds if s["doc_id"] in args.only]
    sem = asyncio.Semaphore(args.concurrency)
    browser = Browser()
    limits = httpx.Limits(max_connections=args.concurrency * 2)
    headers = {"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"}
    async with httpx.AsyncClient(follow_redirects=True, timeout=30, limits=limits, headers=headers) as client, \
            httpx.AsyncClient(follow_redirects=True, timeout=60, limits=limits, headers=headers,
                              proxy=args.wayback_proxy, trust_env=args.wayback_proxy is None) as wayback_client:
        WAYBACK_CLIENT = wayback_client
        WAYBACK_OK = await wayback_reachable(wayback_client)
        print(f"Wayback Machine reachable: {WAYBACK_OK} | legacy HTML available for {len(LEGACY)} URLs")

        async def guarded(seed: dict) -> dict:
            async with sem:
                return await process(seed, client, browser, args.force, args.upgrade_legacy)

        metas = await asyncio.gather(*(guarded(s) for s in seeds))
    await browser.close()

    ok = [m for m in metas if m["validation"]["ok"]]
    print(f"\n{len(ok)}/{len(metas)} documents passed validation")
    print("method of passing docs:", dict(Counter(m["method"] for m in ok)))
    print("failure reasons:", dict(Counter(r for m in metas if not m["validation"]["ok"] for r in m["validation"]["reasons"])))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--only", nargs="+")
    parser.add_argument("--concurrency", type=int, default=6)
    parser.add_argument("--wayback-proxy", default=None,
                        help="proxy for web.archive.org only, e.g. socks5://127.0.0.1:1081 from `ssh -N -D 1081 srv`")
    parser.add_argument("--upgrade-legacy", action="store_true",
                        help="refetch documents that only passed via legacy HTML (useful once Wayback is reachable)")
    asyncio.run(main_async(parser.parse_args()))


if __name__ == "__main__":
    main()
