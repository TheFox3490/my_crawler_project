"""
HTML / PDF -> markdown + metadata, without an LLM. Same policy as pipeline/extract.py:

  - domain rules (reader.rules) rewrite the HTML first where a site's layout defeats generic extraction
  - trafilatura in default (precision) mode; recall mode when default keeps < 80% of recall's text.
    Chosen on 156 documents against the old LLM-made markdown: precision-only dropped bullet lists
    (remediation items) and left 23 docs with >20% text missing; this policy left 4
  - a paragraph that is only a short bold phrase becomes a ### heading
  - PDFs: the text layer, one paragraph per blank-line-separated block
"""
from __future__ import annotations

import html as html_lib
import re
from dataclasses import dataclass

import trafilatura
from lxml import etree
from lxml import html as lh

from reader.fetch import Page, page_title, pdf_text
from reader.rules import find_rule

RECALL_SWITCH_RATIO = 0.8


@dataclass
class Extraction:
    markdown: str
    mode: str            # "default" | "recall" | "pdf" | "selector-text"
    rule: str | None
    title: str | None
    date: str | None
    author: str | None
    default_chars: int = 0
    recall_chars: int = 0


AD_LABEL = re.compile(r"^\s*(?:реклама|advertisement|advertising|sponsored|ad|anzeige|publicité)\s*$", re.I)


def clean_html(html: str) -> str:
    """
    Generic fixes before extraction:
      - layout tables (a table holding paragraphs, nested tables or many divs, as on 3dnews.ru where the
        whole page sits in td#content-column) become divs; inside a table cell trafilatura merges all
        paragraphs into one line and drops the real data tables nested in it
      - elements whose whole text is an ad label ("реклама", "Advertisement") are removed; they otherwise
        surface as headings between sections
    """
    try:
        tree = lh.fromstring(html)
    except Exception:
        return html
    changed = False
    # MediaWiki (Wikipedia and other wikis): "[edit | edit source]" links, footnote markers, navigation boxes
    if tree.xpath("//*[contains(@class, 'mw-parser-output')]"):
        junk = ("mw-editsection", "navbox", "mw-jump-link", "catlinks", "printfooter", "noprint", "mw-cite-backlink",
                "metadata", "sistersitebox", "ambox", "vertical-navbox")
        cond = " or ".join(f"contains(concat(' ', normalize-space(@class), ' '), ' {c} ')" for c in junk)
        for el in tree.xpath(f"//*[{cond}]|//sup[contains(@class, 'reference')]|//sup[contains(@class, 'noprint')]"):
            if el.getparent() is not None:
                el.drop_tree()
                changed = True
    for table in tree.xpath("//table"):
        if table.tag != "table":
            continue
        if len(table.xpath(".//p")) >= 5 or table.xpath(".//table") or len(table.xpath(".//div")) >= 10:
            for row in table.xpath("./tr|./tbody/tr|./thead/tr|./tfoot/tr"):
                for cell in row.xpath("./td|./th"):
                    cell.tag = "div"
                row.tag = "div"
            for part in table.xpath("./tbody|./thead|./tfoot"):
                part.tag = "div"
            table.tag = "div"
            changed = True
    # <p class="h2"> styled as a heading (3dnews.ru section titles) -> a real heading
    for el in tree.xpath("//*[self::p or self::div or self::span][contains(concat(' ', normalize-space(@class), ' '), ' h1 ') "
                         "or contains(concat(' ', normalize-space(@class), ' '), ' h2 ') "
                         "or contains(concat(' ', normalize-space(@class), ' '), ' h3 ')]"):
        if len(el.text_content()) < 150 and not el.xpath(".//p|.//div|.//table"):
            el.tag = "h2"
            changed = True
    # a heading made only of in-page anchor links reads as link boilerplate to trafilatura and is dropped
    for a in tree.xpath("//*[self::h1 or self::h2 or self::h3 or self::h4]//a[starts-with(@href, '#') or @name]"):
        if re.fullmatch(r"[\s⇡↑#¶§]*", a.text_content()):
            a.drop_tree()
        else:
            a.drop_tag()
        changed = True
    for el in tree.xpath("//*[not(self::title)][not(*)][string-length(normalize-space()) < 20]"):
        if AD_LABEL.match(el.text_content()) and el.getparent() is not None:
            el.drop_tree()
            changed = True
    return lh.tostring(tree, encoding="unicode") if changed else html


def promote_container(html: str) -> str | None:
    """
    trafilatura keeps headings only when it recognises the content container (<article>, some known
    classes); from other <div>s, even inside <main>, it returns the paragraphs without them (3dnews.ru,
    kubernetes.io). The div holding the most paragraph text is renamed <article>, unless it already sits
    in one. Returns None when nothing changes.
    """
    try:
        tree = lh.fromstring(html)
    except Exception:
        return None
    best, best_chars = None, 1000
    # danluu.com keeps the whole post as <p>s directly under <main>, so not only divs are candidates;
    # its HTML has no <body> tag and lxml leaves everything inside <head>, so no //body prefix
    for div in tree.xpath("//*[self::div or self::main or self::section or self::td][count(p) >= 3]"):
        chars = sum(len(p.text_content()) for p in div.xpath("./p"))
        if chars > best_chars:
            best, best_chars = div, chars
    if best is None or best.xpath("ancestor::article"):
        return None
    best.tag = "article"
    return lh.tostring(tree, encoding="unicode")


def apply_selectors(html: str, target_selector: str | None, remove_selector: str | None) -> str:
    """CSS selectors as in r.jina.ai's X-Target-Selector / X-Remove-Selector (comma lists allowed)."""
    if not (target_selector or remove_selector):
        return html
    tree = lh.fromstring(html)
    if remove_selector:
        for el in tree.cssselect(remove_selector):
            if el.getparent() is not None:
                el.getparent().remove(el)
    if target_selector:
        picked = tree.cssselect(target_selector)
        if picked:
            head = tree.find("head")
            head_html = lh.tostring(head, encoding="unicode") if head is not None else ""
            body = "".join(lh.tostring(el, encoding="unicode") for el in picked)
            return f"<html>{head_html}<body><article>{body}</article></body></html>"
    return lh.tostring(tree, encoding="unicode")


def trafilatura_markdown(html: str, url: str, keep_links: bool) -> tuple[str, str, int, int]:
    common = dict(url=url, output_format="markdown", include_tables=True, include_formatting=True,
                  include_links=keep_links, include_comments=False)
    default = trafilatura.extract(html, **common) or ""
    recall = trafilatura.extract(html, favor_recall=True, **common) or ""
    if len(default) < RECALL_SWITCH_RATIO * len(recall):
        return recall, "recall", len(default), len(recall)
    return default, "default", len(default), len(recall)


BLOCK_TAGS = {"div", "p", "li", "section", "article", "main", "h1", "h2", "h3", "h4", "h5", "h6", "tr",
              "blockquote", "pre", "br", "ul", "ol", "table", "header", "footer"}


def text_fallback(html: str) -> str:
    """
    Visible text, one line per block element. For pages trafilatura cannot segment: apps rendered as
    nested <div>s with no <p> (React Native Web, e.g. bsky.app) yield almost nothing from it.
    """
    tree = lh.fromstring(html)
    body = tree.find("body")
    if body is None:  # no <body> tag: lxml may leave the content in <head>
        body = tree
    for el in body.xpath(".//script|.//style|.//noscript|.//template|.//svg|.//nav|.//*[@aria-hidden='true']"):
        el.drop_tree()
    parts: list[str] = []
    for event, el in etree.iterwalk(body, events=("start", "end")):
        if not isinstance(el.tag, str):
            continue
        if event == "start":
            if el.tag in BLOCK_TAGS:
                parts.append("\n")
            if el.text:
                parts.append(el.text)
        else:
            if el.tag in BLOCK_TAGS:
                parts.append("\n")
            if el.tail:
                parts.append(el.tail)
    lines = [re.sub(r"\s+", " ", line).strip() for line in "".join(parts).split("\n")]
    out: list[str] = []
    for line in lines:
        if line and (not out or line != out[-1]):
            out.append(line)
    return "\n\n".join(out)


EMPHASIS = re.compile(r"\*\*|\*")


def space_after_emphasis(line: str) -> str:
    """
    trafilatura drops the space after bold/italic that is the first child of its block
    (<cite><i>Author</i> Title> -> "*Author*Title"); re-insert it where a closing marker touches a word.
    """
    if "*" not in line:
        return line
    out, pos, open_ = [], 0, {"**": False, "*": False}
    for m in EMPHASIS.finditer(line):
        tok, s, e = m.group(), m.start(), m.end()
        out.append(line[pos:e])
        pos = e
        before = line[s - 1] if s else " "
        after = line[e] if e < len(line) else " "
        if not open_[tok] and not after.isspace():
            open_[tok] = True
            if before.isalnum():  # the same loss before an inline element: "call is**not**"
                out[-1] = out[-1][: -len(tok)] + " " + tok
        elif open_[tok] and not before.isspace():
            open_[tok] = False
            if after.isalnum():
                out.append(" ")
    out.append(line[pos:])
    return "".join(out)


def tidy(markdown: str) -> str:
    markdown = "\n".join(space_after_emphasis(line) for line in markdown.split("\n"))
    markdown = re.sub(r"(?m)^\*\*([^*\n]{3,90}?)\*\*\s*$", r"### \1", markdown)
    markdown = re.sub(r"(?m)^(#{1,6} )[⇡↑#\s]+", r"\1", markdown)  # back-to-top anchors glued to headings
    return re.sub(r"\n{3,}", "\n\n", markdown).strip()


def metadata(html: str, url: str) -> dict:
    try:
        m = trafilatura.extract_metadata(html, default_url=url)
    except Exception:
        m = None
    title = (m.title if m else None) or page_title(html) or None
    return {"title": html_lib.unescape(title) if title else None,
            "date": m.date if m else None, "author": m.author if m else None}


NOT_A_TITLE = re.compile(r"copyright|©|permission|licen[cs]e|arxiv|doi:|https?://|all rights reserved|^\d", re.I)


def pdf_title_guess(paragraphs: list[str]) -> str | None:
    """First short capitalised line near the top that is not a licence / header line or a sentence."""
    for line in "\n".join(paragraphs[:8]).split("\n")[:40]:
        line = line.strip()
        if 2 <= len(line.split()) <= 20 and len(line) < 150 and line[:1].isupper() \
                and not NOT_A_TITLE.search(line) and not line.endswith((".", ",", ";")):
            return line
    return None


def extract(page: Page, target_selector: str | None = None, remove_selector: str | None = None,
            keep_links: bool = False) -> Extraction:
    if page.pdf:
        paragraphs, meta = pdf_text(page.pdf)
        title = meta["title"] or pdf_title_guess(paragraphs)
        md = "\n\n".join(paragraphs)
        return Extraction(md, "pdf", None, title, meta["date"], meta["author"], len(md), len(md))

    meta = metadata(page.html, page.final_url)
    html = page.html
    found = find_rule(page.final_url) or find_rule(page.url)
    if found:
        try:
            html = found.apply(lh.fromstring(html))
        except Exception:
            found = None
    html = clean_html(html)
    html = apply_selectors(html, target_selector, remove_selector)
    md, mode, d_chars, r_chars = trafilatura_markdown(html, page.final_url, keep_links)
    promoted = None if target_selector else promote_container(html)
    if promoted:
        # the container guess can pick one of several content blocks: keep it only if no text is lost
        p_md, p_mode, p_d, p_r = trafilatura_markdown(promoted, page.final_url, keep_links)
        if len(p_md) >= len(md):
            md, mode, d_chars, r_chars = p_md, p_mode, p_d, p_r
    if len(md) < 600 and not target_selector:
        fallback = text_fallback(html)
        if len(fallback) > 3 * max(len(md), 200):
            md, mode = fallback, "text-fallback"
    if not md and target_selector:
        # trafilatura can reject a small fragment as boilerplate; the user asked for it explicitly
        md, mode = re.sub(r"[ \t]+", " ", lh.fromstring(html).text_content()).strip(), "selector-text"
    return Extraction(tidy(md), mode, found.name if found else None, meta["title"], meta["date"],
                      meta["author"], d_chars, r_chars)
