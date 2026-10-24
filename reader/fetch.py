"""
Getting the bytes: plain HTTP (httpx), a headless browser (Crawl4AI / Playwright) and PDFs.

Also the checks that decide whether a fetched page is usable (`validate`) and whether a page that
looks usable was probably not rendered yet (`js_signals`). Logic carried over from pipeline/fetch.py,
without the seed/Wayback/legacy specifics.
"""
from __future__ import annotations

import asyncio
import codecs
import io
import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

import httpx

USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
HEADERS = {"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"}
HONEST_USER_AGENT = "local-reader/0.1 (python-httpx)"
HONEST_UA_RETRY_STATUSES = {403, 406, 419}
MIN_TEXT_CHARS = 600

SOFT_404 = re.compile(r"\b(404|page not found|not found|no longer available|does(?: not|n't) exist|"
                      r"page (?:you|you're) (?:are )?looking for|article not found)\b", re.I)
CHALLENGE = re.compile(r"just a moment\.\.\.|attention required|cf-browser-verification|cf_chl_|"
                       r"enable javascript and cookies|checking your browser|captcha", re.I)
PARKED = re.compile(r"domain (?:is )?for sale|buy this domain|this domain (?:may be|is) for sale|"
                    r"parked (?:free|domain)|hugedomains|sedoparking|dan\.com", re.I)
JS_REQUIRED = re.compile(r"enable javascript|requires javascript|you need to enable javascript", re.I)

# signs that the static HTML is a shell that JavaScript fills in
EMPTY_MOUNT = re.compile(r"<div[^>]+id=[\"'](?:root|app|__next|__nuxt|___gatsby)[\"'][^>]*>\s*</div>", re.I)
JS_STATE = re.compile(r"__NEXT_DATA__|window\.__NUXT__|window\.__INITIAL_STATE__|window\.__APOLLO_STATE__", re.I)
NOSCRIPT_WARNING = re.compile(r"<noscript[^>]*>(?:(?!</noscript>).){0,600}?"
                              r"(?:enable|requires?|need|turn on)\s+(?:javascript|js)\b", re.I | re.S)

# reasons a browser render can plausibly fix
BROWSER_FIXABLE = ("too_little_text", "bot_challenge", "http_403", "http_429", "http_503", "fetch_error", "empty_body")

# Removes common consent managers and fixed overlays, restores scrolling; clicks nothing.
# Crawl4AI's own remove_overlay_elements is not used: it deletes any full-screen fixed element, which
# on React Native Web apps (bsky.app) is the app root itself, and the script runs before such apps have
# rendered their content. Here a fixed element is removed only when its text reads like a banner.
CLEANUP_JS = """
(() => {
  const banner = /cookie|consent|gdpr|privacy|accept all|subscribe|newsletter|sign up|куки|cookies|согла/i;
  for (const el of Array.from(document.querySelectorAll('body *'))) {
    const cs = getComputedStyle(el);
    if (cs.position === 'fixed' || cs.position === 'sticky') {
      const text = el.innerText || '';
      if (text.length < 2000 && banner.test(text)) el.remove();
    }
  }
  const sel = ['#onetrust-consent-sdk', '#onetrust-banner-sdk', '#CybotCookiebotDialog', '#didomi-host',
    '.qc-cmp2-container', '.fc-consent-root', '#truste-consent-track', '.cc-window', '.cookie-banner',
    '#cookie-banner', '[id*="cookie-consent"]', '[class*="cookie-consent"]', '[id*="cookieConsent"]',
    '[aria-label*="cookie" i][role="dialog"]', '[class*="gdpr"]', '#gdpr-banner'];
  for (const s of sel) { try { document.querySelectorAll(s).forEach(e => e.remove()); } catch (e) {} }
  for (const el of [document.documentElement, document.body]) {
    if (el) { el.style.overflow = 'auto'; el.classList.remove('modal-open', 'no-scroll'); }
  }
})();
"""


@dataclass
class Page:
    url: str                 # requested
    final_url: str
    engine: str              # "static" | "browser"
    status: int | None = None
    html: str = ""
    pdf: bytes | None = None  # set when the response was a PDF
    error: str | None = None
    content_type: str = ""

    def to_cache(self) -> dict:
        import base64
        return {"url": self.url, "final_url": self.final_url, "engine": self.engine, "status": self.status,
                "html": self.html, "error": self.error, "content_type": self.content_type,
                "pdf": base64.b64encode(self.pdf).decode() if self.pdf else None}

    @classmethod
    def from_cache(cls, d: dict) -> "Page":
        import base64
        d = dict(d)
        d["pdf"] = base64.b64decode(d["pdf"]) if d.get("pdf") else None
        return cls(**d)


@dataclass
class Validation:
    ok: bool
    reasons: list[str] = field(default_factory=list)
    text_chars: int = 0

    def as_dict(self) -> dict:
        return {"ok": self.ok, "reasons": self.reasons, "text_chars": self.text_chars}


def page_title(html: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    return re.sub(r"\s+", " ", m.group(1)).strip()[:200] if m else ""


def path_depth(url: str) -> int:
    return len([p for p in urlparse(url).path.split("/") if p])


def validate(page: Page, text: str) -> Validation:
    """`text` is the main text extracted from the page (the markdown that would be returned)."""
    if page.error and not (page.html or page.pdf):
        return Validation(False, [f"fetch_error: {page.error}"], 0)
    if not (page.html or page.pdf):
        return Validation(False, [f"empty_body_http_{page.status}"], 0)
    reasons = []
    html = page.html
    title = page_title(html)
    head = f"{title}\n{text[:400]}"
    # provided content (reader.read_html) has no HTTP exchange; a missing status is not a failure there
    if (page.status is None and page.engine != "provided") or (page.status or 0) >= 400:
        reasons.append(f"http_{page.status}")
    if not page.pdf:
        if CHALLENGE.search(title) or (len(text) < MIN_TEXT_CHARS and CHALLENGE.search(html[:20000])):
            reasons.append("bot_challenge")
        if PARKED.search(head):
            reasons.append("parked_domain")
        if len(text) < 1500 and SOFT_404.search(title or text[:300]):
            reasons.append("soft_404")
        if (path_depth(page.url) >= 1 and path_depth(page.final_url) == 0 and not urlparse(page.url).query):
            reasons.append("redirect_to_homepage")
    if len(text) < MIN_TEXT_CHARS:
        reasons.append("too_little_text" + ("_js" if JS_REQUIRED.search(html[:50000]) else ""))
    return Validation(not reasons, reasons, len(text))


def js_signals(html: str, default_chars: int, recall_chars: int) -> list[str]:
    """
    Reasons to suspect the static HTML is not what a reader sees. Any of them makes `auto` render the
    page in a browser as well and keep whichever version has more main text.
      empty_mount     - an SPA mount point (#root, #app, #__next...) with nothing inside
      js_state        - serialized framework state (__NEXT_DATA__, __NUXT__...): the page is hydrated client-side
      noscript_warning- a <noscript> block asking to enable JavaScript
      low_text_ratio  - little main text in a lot of markup
      mode_disagree   - trafilatura's precision and recall modes found very different main text: the
                        layout confuses extraction, as on googleblog.blogspot.com where the static page
                        is a sidebar/feed and the article sits in a JS-driven view (recall picked the
                        feed, 975 chars; precision the post, 3669)
    """
    signals = []
    if EMPTY_MOUNT.search(html):
        signals.append("empty_mount")
    if JS_STATE.search(html):
        signals.append("js_state")
    if NOSCRIPT_WARNING.search(html):
        signals.append("noscript_warning")
    best = max(default_chars, recall_chars)
    if len(html) > 20_000 and best < 2000 and best / len(html) < 0.01:
        signals.append("low_text_ratio")
    if min(default_chars, recall_chars) < 0.5 * best and best > 500:
        signals.append("mode_disagree")
    return signals


def is_pdf_response(r: httpx.Response) -> bool:
    return "application/pdf" in r.headers.get("content-type", "") or r.content[:5] == b"%PDF-"


async def fetch_static(client: httpx.AsyncClient, url: str, retries: int = 2) -> Page:
    """Plain GET, redirects followed, transient network errors retried."""
    error = None
    for attempt in range(retries + 1):
        try:
            r = await client.get(url)
        except (httpx.TransportError, httpx.TimeoutException) as e:
            error = f"{type(e).__name__}: {str(e)[:200]}"
            await asyncio.sleep(1.5 * (attempt + 1))
            continue
        except Exception as e:
            return Page(url, url, "static", error=f"{type(e).__name__}: {str(e)[:200]}")
        if r.status_code in HONEST_UA_RETRY_STATUSES and r.request.headers.get("User-Agent") != HONEST_USER_AGENT:
            # some sites refuse a browser-like UA without a browser's other headers (news.ycombinator.com: 419)
            # but serve a client that says what it is
            try:
                r2 = await client.get(url, headers={"User-Agent": HONEST_USER_AGENT})
                if r2.status_code < 400:
                    r = r2
            except (httpx.TransportError, httpx.TimeoutException):
                pass
        ctype = r.headers.get("content-type", "")
        if is_pdf_response(r):
            return Page(url, str(r.url), "static", r.status_code, pdf=r.content, content_type="application/pdf")
        return Page(url, str(r.url), "static", r.status_code, html=decode_html(r.content, r.charset_encoding),
                    content_type=ctype)
    return Page(url, url, "static", error=error)


META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?\s*([\w.:-]+)""", re.I)
BOMS = ((codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16"))


def decode_html(content: bytes, header_charset: str | None) -> str:
    """
    Bytes -> text. httpx alone trusts only the Content-Type charset and otherwise assumes UTF-8, which turns
    legacy Russian pages declaring windows-1251 / koi8-r only in <meta> (or nowhere) into U+FFFD soup.
    Order: BOM, header charset, <meta> charset (both only if the bytes really decode with them: servers
    send charset=utf-8 for cp1251 pages), strict UTF-8, then statistical detection.
    """
    for bom, encoding in BOMS:
        if content.startswith(bom):
            return content.decode(encoding, errors="replace")
    meta = META_CHARSET.search(content[:8192])
    declared = [header_charset, meta.group(1).decode("ascii", "ignore") if meta else None]
    for encoding in [e for e in declared if e] + ["utf-8"]:
        try:
            return content.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    try:
        from charset_normalizer import from_bytes

        best = from_bytes(content).best()
        if best is not None:
            return str(best)
    except ImportError:
        pass
    return content.decode("utf-8", errors="replace")


def pdf_text(data: bytes) -> tuple[list[str], dict]:
    """Paragraphs of a PDF's text layer and its document info (title, author, date)."""
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    info = reader.metadata or {}
    paragraphs = []
    for page in reader.pages:
        text = page.extract_text() or ""
        paragraphs += [re.sub(r"[ \t]+", " ", p).strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    date = None
    raw_date = str(info.get("/CreationDate") or "")
    m = re.match(r"D:(\d{4})(\d{2})?(\d{2})?", raw_date)
    if m:
        date = "-".join(g for g in m.groups() if g)
    meta = {"title": str(info.get("/Title") or "").strip() or None,
            "author": str(info.get("/Author") or "").strip() or None, "date": date}
    return [p for p in paragraphs if p], meta


class Browser:
    """Lazy Crawl4AI browser; one page at a time (the slow, fragile path)."""

    def __init__(self, page_timeout_ms: int = 60_000, proxy: str | None = None) -> None:
        self._crawler = None
        self._lock = asyncio.Lock()
        self.page_timeout_ms = page_timeout_ms
        self.proxy = proxy  # same proxy as the HTTP client, e.g. socks5://127.0.0.1:1081

    async def _ensure(self):
        from crawl4ai import AsyncWebCrawler, BrowserConfig

        if self._crawler is None:
            self._crawler = AsyncWebCrawler(config=BrowserConfig(
                headless=True, verbose=False, user_agent=USER_AGENT,
                proxy_config={"server": self.proxy} if self.proxy else None))
            await self._crawler.start()
        return self._crawler

    async def fetch(self, url: str) -> Page:
        from crawl4ai import CacheMode, CrawlerRunConfig

        async with self._lock:
            try:
                crawler = await self._ensure()
            except Exception as e:
                return Page(url, url, "browser", error=f"browser unavailable: {type(e).__name__}: {str(e)[:200]}")
            last_error = None
            # network idle first, with a short limit: pages that keep connections open (github.com) never
            # go idle; then DOM ready
            for wait_until, timeout in (("networkidle", 20_000), ("domcontentloaded", self.page_timeout_ms)):
                cfg = CrawlerRunConfig(
                    cache_mode=CacheMode.BYPASS, wait_until=wait_until, page_timeout=timeout,
                    scan_full_page=True, scroll_delay=0.3, max_scroll_steps=25,  # lazy-loaded content
                    js_code=CLEANUP_JS,
                    delay_before_return_html=1.0, verbose=False)
                try:
                    r = await crawler.arun(url=url, config=cfg)
                except Exception as e:
                    last_error = f"{type(e).__name__}: {str(e)[:200]}"
                    continue
                if r.success and r.html:
                    final = getattr(r, "redirected_url", None) or url
                    return Page(url, final, "browser", getattr(r, "status_code", None), html=r.html)
                last_error = (r.error_message or "empty page")[:300]
            return Page(url, url, "browser", error=last_error)

    async def close(self) -> None:
        if self._crawler is not None:
            try:
                await self._crawler.close()
            finally:
                self._crawler = None
