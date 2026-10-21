"""
read_url: URL -> clean markdown + metadata.

Engine "auto":
  1. static HTTP fetch, extract, validate
  2. render in a headless browser when
       - validation failed for a reason a browser can fix (too little text, bot wall, 403/429/503, network), or
       - static passed but looks unrendered (reader.fetch.js_signals: empty SPA mount, framework state,
         <noscript> warning, low text/markup ratio, precision/recall extraction disagreeing)
  3. keep the version that passes validation; if both pass, the one with more main text
PDFs never go to the browser. Bot walls are reported, not bypassed.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass

import httpx

from reader.cache import DiskCache
from reader.extract import Extraction, extract
from reader.fetch import BROWSER_FIXABLE, HEADERS, Browser, Page, Validation, fetch_static, js_signals, validate

ENGINES = ("auto", "static", "browser")


@dataclass
class Candidate:
    page: Page
    extraction: Extraction
    validation: Validation
    signals: list[str]
    cached: bool

    def attempt(self) -> dict:
        return {"engine": self.page.engine, "status": self.page.status, "final_url": self.page.final_url,
                "cached": self.cached, "error": self.page.error, "mode": self.extraction.mode,
                "signals": self.signals, **self.validation.as_dict()}


class Reader:
    """Holds an HTTP client, a lazily started browser and the cache; reuse it for many URLs."""

    def __init__(self, cache: DiskCache | None | bool = True, timeout: float = 30, proxy: str | None = None,
                 concurrency: int = 8) -> None:
        self.cache = DiskCache() if cache is True else (cache or None)
        self.client = httpx.AsyncClient(follow_redirects=True, timeout=timeout, headers=HEADERS, proxy=proxy,
                                        limits=httpx.Limits(max_connections=concurrency * 2))
        self.browser = Browser()

    async def __aenter__(self) -> "Reader":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    async def close(self) -> None:
        await self.client.aclose()
        await self.browser.close()

    async def _fetch(self, engine: str, url: str, refresh: bool) -> tuple[Page, bool]:
        if self.cache and not refresh:
            hit = self.cache.get(engine, url)
            if hit:
                return Page.from_cache(hit), True
        page = await (fetch_static(self.client, url) if engine == "static" else self.browser.fetch(url))
        # network errors, server errors and empty bodies are transient: not cached
        if self.cache and not page.error and (page.status or 0) < 500 and (page.html or page.pdf):
            self.cache.set(engine, url, page.to_cache())
        return page, False

    async def _candidate(self, engine: str, url: str, refresh: bool, opts: dict) -> Candidate:
        page, cached = await self._fetch(engine, url, refresh)
        ex = extract(page, **opts) if (page.html or page.pdf) else Extraction("", "none", None, None, None, None)
        v = validate(page, ex.markdown)
        if opts["target_selector"] and ex.markdown:
            # the caller chose the region; a short selection is what they asked for
            v.reasons = [r for r in v.reasons if not r.startswith("too_little_text")]
            v.ok = not v.reasons
        signals = js_signals(page.html, ex.default_chars, ex.recall_chars) if page.html and not page.pdf else []
        return Candidate(page, ex, v, signals, cached)

    async def read(self, url: str, engine: str = "auto", target_selector: str | None = None,
                   remove_selector: str | None = None, keep_links: bool = False, refresh: bool = False) -> dict:
        if engine not in ENGINES:
            raise ValueError(f"engine must be one of {ENGINES}")
        if "://" not in url:
            url = "https://" + url
        opts = dict(target_selector=target_selector, remove_selector=remove_selector, keep_links=keep_links)
        tried: list[Candidate] = []
        why_browser = None
        if engine in ("auto", "static"):
            tried.append(await self._candidate("static", url, refresh, opts))
        if engine == "auto":
            s = tried[0]
            if not s.page.pdf:
                if not s.validation.ok and any(r.startswith(BROWSER_FIXABLE) for r in s.validation.reasons):
                    why_browser = "static_failed"
                elif s.validation.ok and s.signals:
                    why_browser = "static_doubtful"
        if engine == "browser" or why_browser:
            tried.append(await self._candidate("browser", url, refresh, opts))
        best = choose(tried)
        return {
            "url": url,
            "final_url": best.page.final_url,
            "title": best.extraction.title,
            "date": best.extraction.date,
            "author": best.extraction.author,
            "markdown": best.extraction.markdown,
            "engine_used": best.page.engine,
            "validation": {**best.validation.as_dict(), "signals": best.signals, "mode": best.extraction.mode,
                           "rule": best.extraction.rule, "browser_reason": why_browser,
                           "attempts": [c.attempt() for c in tried]},
        }


def choose(tried: list[Candidate]) -> Candidate:
    """Passing beats failing; then more main text; ties keep the earlier (cheaper, static) attempt."""
    best = tried[0]
    for c in tried[1:]:
        if (c.validation.ok, c.validation.text_chars) > (best.validation.ok, best.validation.text_chars):
            best = c
    return best


async def aread_url(url: str, engine: str = "auto", target_selector: str | None = None,
                    remove_selector: str | None = None, keep_links: bool = False, *, cache: bool = True,
                    refresh: bool = False, proxy: str | None = None) -> dict:
    async with Reader(cache=cache, proxy=proxy) as reader:
        return await reader.read(url, engine, target_selector, remove_selector, keep_links, refresh)


def read_url(url: str, engine: str = "auto", target_selector: str | None = None,
             remove_selector: str | None = None, keep_links: bool = False, *, cache: bool = True,
             refresh: bool = False, proxy: str | None = None) -> dict:
    """
    Returns {"markdown", "title", "date", "author", "final_url", "engine_used", "validation", "url"}.
    One-shot helper that starts (and stops) its own browser if needed; use Reader for many URLs.
    """
    return asyncio.run(aread_url(url, engine, target_selector, remove_selector, keep_links,
                                 cache=cache, refresh=refresh, proxy=proxy))
