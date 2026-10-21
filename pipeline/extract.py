"""
Stage 3: raw.html -> content.md for every successfully fetched document, without an LLM.

  - PDFs (fetched as text wrapped in HTML) become plain paragraphs
  - domain rules run first where a site's layout defeats generic extraction:
      Google Cloud / Workspace status pages keep the whole report inside a table cell of an
      update log; the table is unwrapped into one section per update before extraction
  - trafilatura extracts markdown in precision mode; if that loses a lot of text compared with
    recall mode (more than 40%), recall mode is used instead

Outputs per document: content.md and extract.json (method, sizes, mode chosen).

Usage:
    python -m pipeline.extract              # all docs with ok meta.json
    python -m pipeline.extract --only <id>
"""
from __future__ import annotations

import argparse
import html as html_lib
import re
import sys
from collections import Counter
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import trafilatura  # noqa: E402
from lxml import etree  # noqa: E402
from lxml import html as lh  # noqa: E402

from pipeline.common import DOCS_DIR, read_json, write_json  # noqa: E402
from pipeline.fetch import PDF_MARKER  # noqa: E402

RECALL_SWITCH_RATIO = 0.8
REPORT_MARKERS = re.compile(r"incident report|issue summary|root cause", re.I)
MAX_ROUTINE_UPDATE_CHARS = 10_000


def unwrap_google_status(tree: lh.HtmlElement) -> str:
    """Status-page update log -> one <section> per row with the description cell's own markup."""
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
        reports = [html for is_report, _, html in updates if is_report]
        routine_chars = sum(n for is_report, n, _ in updates if not is_report)
        if reports and routine_chars > MAX_ROUTINE_UPDATE_CHARS:
            sections = reports
        else:
            sections = [html for _, _, html in updates]
        replacement = lh.fragment_fromstring("<div>" + "".join(sections) + "</div>")
        table.getparent().replace(table, replacement)
    # the region list is long and carries no meaning for search
    for heading in tree.xpath("//*[self::h2 or self::h3][contains(., 'affected location')]"):
        sibling = heading.getnext()
        if sibling is not None:
            sibling.getparent().remove(sibling)
        heading.getparent().remove(heading)
    return lh.tostring(tree, encoding="unicode")


DOMAIN_RULES = {
    "status.cloud.google.com": unwrap_google_status,
    "www.google.com": unwrap_google_status,  # /appsstatus/dashboard/incidents/...
}


def pdf_markdown(raw: str) -> str:
    tree = lh.fromstring(raw.replace(PDF_MARKER, ""))
    paragraphs = [re.sub(r"[ \t]+", " ", p.text_content()).strip() for p in tree.xpath("//p")]
    return "\n\n".join(p for p in paragraphs if p)


def trafilatura_markdown(raw: str, url: str) -> tuple[str, str]:
    """
    Default mode, switching to recall when default loses more than 20% of the text.
    Chosen by comparing policies against the old LLM-made markdown on 156 documents (data/extract_vs_llm.json):
    precision-only dropped bullet lists (remediation items) and left 23 docs with >20% text missing; this
    policy leaves 4, at <1 p.p. more extra text.
    """
    common = dict(url=url, output_format="markdown", include_tables=True, include_formatting=True,
                  include_links=False, include_comments=False)
    default = trafilatura.extract(raw, **common) or ""
    recall = trafilatura.extract(raw, favor_recall=True, **common) or ""
    if len(default) < RECALL_SWITCH_RATIO * len(recall):
        return recall, "recall"
    return default, "default"


def extract_one(doc_dir: Path) -> dict | None:
    meta = read_json(doc_dir / "meta.json")
    if not meta or not meta["validation"]["ok"]:
        return None
    raw = (doc_dir / "raw.html").read_text(encoding="utf-8")
    url = meta["url"]
    rule = None
    if raw.startswith(PDF_MARKER):
        markdown, mode, method = pdf_markdown(raw), "pdf", "pdf"
    else:
        host = urlparse(url).netloc.lower()
        rule = DOMAIN_RULES.get(host)
        if rule and (host != "www.google.com" or "/appsstatus/" in url):
            raw = rule(lh.fromstring(raw))
        else:
            rule = None
        markdown, mode = trafilatura_markdown(raw, url)
        method = "trafilatura" + (f"+{rule.__name__}" if rule else "")

    # a paragraph that is only a short bold phrase is a subheading in disguise; make it one for chunking
    markdown = re.sub(r"(?m)^\*\*([^*\n]{3,90}?)\*\*\s*$", r"### \1", markdown)
    markdown = re.sub(r"\n{3,}", "\n\n", markdown).strip()
    (doc_dir / "content.md").write_text(markdown + "\n", encoding="utf-8")
    info = {"method": method, "mode": mode, "chars": len(markdown),
            "headings": len(re.findall(r"(?m)^#{1,6} ", markdown))}
    write_json(doc_dir / "extract.json", info)
    return info


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", nargs="+")
    args = parser.parse_args()

    dirs = [d for d in sorted(DOCS_DIR.iterdir()) if d.is_dir() and (not args.only or d.name in args.only)]
    results = {d.name: extract_one(d) for d in dirs}
    done = {k: v for k, v in results.items() if v}
    print(f"extracted {len(done)}/{len(dirs)} documents")
    print("method:", dict(Counter(v["method"] for v in done.values())))
    print("mode:", dict(Counter(v["mode"] for v in done.values())))
    short = sorted((v["chars"], k) for k, v in done.items() if v["chars"] < 1500)
    print(f"short (<1500 chars): {len(short)}", short[:15])


if __name__ == "__main__":
    main()
