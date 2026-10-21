"""
Domain rules: HTML rewrites for sites whose layout defeats generic extraction. A rule runs before
trafilatura and returns the rewritten HTML.

Add one with the decorator:

    from reader.rules import rule

    @rule(lambda u: u.netloc == "example.com" and u.path.startswith("/incidents/"))
    def example_incidents(tree):   # lxml.html element of the whole page
        ...
        return lxml.html.tostring(tree, encoding="unicode")
"""
from __future__ import annotations

import html as html_lib
import re
from dataclasses import dataclass
from typing import Callable
from urllib.parse import ParseResult, urlparse

from lxml import etree
from lxml import html as lh


@dataclass
class Rule:
    name: str
    matches: Callable[[ParseResult], bool]
    apply: Callable[[lh.HtmlElement], str]


RULES: list[Rule] = []


def rule(matches: Callable[[ParseResult], bool], name: str | None = None):
    def register(fn: Callable[[lh.HtmlElement], str]):
        RULES.append(Rule(name or fn.__name__, matches, fn))
        return fn
    return register


ARCHIVE_URL = re.compile(r"^https?://(?:web\.|wayback\.)?archive\.org/web/[^/]+/(.+)$", re.I)


def original_url(url: str) -> str:
    """Wayback snapshot address -> the archived page's own address; other URLs unchanged."""
    m = ARCHIVE_URL.match(url.strip())
    if not m:
        return url.strip()
    return m.group(1) if re.match(r"^https?://", m.group(1), re.I) else "http://" + m.group(1)


def find_rule(url: str) -> Rule | None:
    # a Wayback snapshot of a status page gets that site's rule, not web.archive.org's (none)
    parsed = urlparse(original_url(url))
    parsed = parsed._replace(netloc=parsed.netloc.lower())
    return next((r for r in RULES if r.matches(parsed)), None)


@rule(lambda u: u.netloc == "news.ycombinator.com" and u.path == "/item")
def hacker_news(tree: lh.HtmlElement) -> str:
    """
    Hacker News threads are nested table rows; generic extraction keeps a handful of comments. Rebuilt as
    title, the post's text, then one block per comment ("**user** (reply depth N)") in thread order.
    """
    title = " ".join(t.text_content() for t in tree.xpath("//span[@class='titleline']/a[1]")) or \
        (tree.findtext(".//title") or "")
    link = tree.xpath("//span[@class='titleline']/a[1]/@href")
    parts = [f"<h1>{html_lib.escape(title)}</h1>"]
    if link and link[0].startswith("http"):
        parts.append(f"<p>{html_lib.escape(link[0])}</p>")
    for top in tree.xpath("//div[contains(@class, 'toptext')]"):
        parts.append(f"<div>{etree.tostring(top, encoding='unicode')}</div>")
    comments = tree.xpath("//tr[contains(concat(' ', @class, ' '), ' comtr ')]")
    if comments:
        parts.append("<h2>Comments</h2>")
    for row in comments:
        user = "".join(row.xpath(".//a[@class='hnuser']/text()")) or "[deleted]"
        depth = (row.xpath(".//td[@class='ind']/@indent") or ["0"])[0]
        body = row.xpath(".//div[contains(@class, 'commtext')]|.//span[contains(@class, 'commtext')]")
        # one <p> per paragraph: inside a <div>, or with HN's unclosed <p>s, trafilatura keeps about a third
        # of the comments
        paragraphs = []
        for el in body:
            for reply in el.xpath(".//div[@class='reply']"):
                reply.getparent().remove(reply)
            for p in el.xpath(".//p"):
                p.text = "\n\n" + (p.text or "")
            paragraphs += [t.strip() for t in el.text_content().split("\n\n") if t.strip()]
        text = "".join(f"<p>{html_lib.escape(t)}</p>" for t in paragraphs)
        reply_note = f" (reply depth {depth})" if depth != "0" else ""
        parts.append(f"<section><p><b>{html_lib.escape(user)}</b>{reply_note}</p>{text}</section>")
    return f"<html><head><title>{html_lib.escape(title)}</title></head><body><article>{''.join(parts)}</article></body></html>"


REPORT_MARKERS =re.compile(r"incident report|issue summary|root cause", re.I)
MAX_ROUTINE_UPDATE_CHARS = 10_000


@rule(lambda u: u.netloc == "status.cloud.google.com"
      or (u.netloc == "www.google.com" and "/appsstatus/" in u.path))
def google_status(tree: lh.HtmlElement) -> str:
    """
    Google Cloud / Workspace status incidents keep the whole report inside a table cell of an update
    log: the table becomes one <section> per update with the description cell's own markup.
    """
    for table in tree.xpath("//table"):
        rows = table.xpath(".//tr")
        if len(rows) < 2:
            continue
        header = [c.text_content().strip().lower() for c in rows[0].xpath("./th|./td")]
        if "description" not in header:
            continue
        updates = []
        for row in rows[1:]:
            cells = row.xpath("./td")
            if len(cells) < 2:
                continue
            stamp = " ".join(c.text_content().strip() for c in cells[:-1] if c.text_content().strip())
            body = "".join(etree.tostring(child, encoding="unicode") for child in cells[-1])
            if not body.strip():
                body = html_lib.escape(cells[-1].text_content())
            text = cells[-1].text_content()
            is_report = len(text) > 1500 and bool(REPORT_MARKERS.search(text[:3000]))
            updates.append((is_report, len(text), f"<section><h2>Update {html_lib.escape(stamp)}</h2>{body}</section>"))
        # Short update logs carry a useful timeline; very long ones (one incident had ~300k chars of
        # near-identical "we apologize" updates) drown the written report, so they are dropped when a report exists.
        reports = [h for is_report, _, h in updates if is_report]
        routine_chars = sum(n for is_report, n, _ in updates if not is_report)
        sections = reports if reports and routine_chars > MAX_ROUTINE_UPDATE_CHARS else [h for _, _, h in updates]
        table.getparent().replace(table, lh.fragment_fromstring("<div>" + "".join(sections) + "</div>"))
    # the region list is long and carries no meaning
    for heading in tree.xpath("//*[self::h2 or self::h3][contains(., 'affected location')]"):
        sibling = heading.getnext()
        if sibling is not None:
            sibling.getparent().remove(sibling)
        heading.getparent().remove(heading)
    return lh.tostring(tree, encoding="unicode")
