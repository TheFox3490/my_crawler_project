"""
Stage 1: build the seed list from curated README lists, without an LLM.

Sources are plain markdown, so links are parsed deterministically:
  danluu/post-mortems   paragraphs "[Company](url). Description..." grouped by "## Category"
  jimmyl02/awesome-...  "- MM-DD-YYYY - [Title](url) by [Company](...)" + an indented description line

Secondary links inside a description (e.g. "Previously Mozilla [posted](url) ...") become their own seeds
marked secondary=True. Seeds are de-duplicated by canonical URL; a Wayback link given in the list is kept
as wayback_url so the fetcher can fall back to it.

Usage:
    python -m pipeline.seeds            # downloads READMEs into data/seed_sources/ if missing
    python -m pipeline.seeds --refresh  # re-download READMEs
"""
from __future__ import annotations

import argparse
import re
import sys
import urllib.request
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.common import DATA_DIR, SEEDS_FILE, canonical_url, doc_id_for, split_wayback, write_jsonl  # noqa: E402

SOURCES = {
    "danluu": "https://raw.githubusercontent.com/danluu/post-mortems/master/README.md",
    "jimmyl02": "https://raw.githubusercontent.com/jimmyl02/awesome-postmortems/main/README.md",
}
SOURCE_DIR = DATA_DIR / "seed_sources"
SKIP_SECTIONS = {"table of contents", "other lists of postmortems", "analysis", "contributors"}

LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
DANLUU_ENTRY_RE = re.compile(r"^\[([^\]]+)\]\((https?://[^)\s]+)\)\.?\s*(.*)$")
JIMMY_ENTRY_RE = re.compile(
    r"^\s*-\s*(\d{2}-\d{2}-\d{4})\s*-\s*\[([^\]]+)\]\((https?://[^)\s]+)\)(?:\s*by\s*\[([^\]]+)\])?"
)


def fetch_sources(refresh: bool) -> dict[str, str]:
    SOURCE_DIR.mkdir(parents=True, exist_ok=True)
    texts = {}
    for name, url in SOURCES.items():
        path = SOURCE_DIR / f"{name}.md"
        if refresh or not path.exists():
            with urllib.request.urlopen(url, timeout=30) as r:
                path.write_bytes(r.read())
        texts[name] = path.read_text(encoding="utf-8")
    return texts


def plain_text(markdown: str) -> str:
    return re.sub(r"\s+", " ", LINK_RE.sub(r"\1", markdown)).strip()


def parse_danluu(text: str) -> list[dict]:
    seeds, section = [], None
    for line in text.splitlines():
        if line.startswith("## "):
            section = line[3:].strip()
            continue
        if not section or section.lower() in SKIP_SECTIONS:
            continue
        m = DANLUU_ENTRY_RE.match(line.strip())
        if not m:
            continue
        name, url, rest = m.groups()
        description = plain_text(rest)
        seeds.append({"name": name, "url": url, "description": description, "category": section,
                      "source": "danluu", "secondary": False})
        for link_text, link_url in LINK_RE.findall(rest):
            seeds.append({"name": name, "url": link_url, "description": description, "category": section,
                          "source": "danluu", "secondary": True, "link_text": link_text})
    return seeds


def parse_jimmyl02(text: str) -> list[dict]:
    seeds, lines = [], text.splitlines()
    for i, line in enumerate(lines):
        m = JIMMY_ENTRY_RE.match(line)
        if not m:
            continue
        date, title, url, company = m.groups()
        description = ""
        if i + 1 < len(lines) and re.match(r"^\s+-\s+", lines[i + 1]):
            description = plain_text(re.sub(r"^\s+-\s+", "", lines[i + 1]))
        mm, dd, yyyy = date.split("-")
        seeds.append({"name": company or title, "title": title, "url": url, "description": description,
                      "date": f"{yyyy}-{mm}-{dd}", "source": "jimmyl02", "secondary": False})
    return seeds


def merge(seeds: list[dict]) -> list[dict]:
    """De-duplicate by canonical URL; keep the first description, collect all sources and wayback links."""
    merged: dict[str, dict] = {}
    for s in seeds:
        original, wayback = split_wayback(s["url"])
        key = canonical_url(s["url"])
        if key not in merged:
            merged[key] = {
                "doc_id": doc_id_for(s["url"]),
                "url": original,
                "wayback_url": wayback,
                "listed_urls": [s["url"]],
                "name": s["name"],
                "title": s.get("title"),
                "description": s["description"],
                "category": s.get("category"),
                "date_hint": s.get("date"),
                "sources": [s["source"]],
                "secondary": s["secondary"],
            }
            continue
        m = merged[key]
        if s["url"] not in m["listed_urls"]:
            m["listed_urls"].append(s["url"])
        if s["source"] not in m["sources"]:
            m["sources"].append(s["source"])
        m["wayback_url"] = m["wayback_url"] or wayback
        m["secondary"] = m["secondary"] and s["secondary"]  # primary wins
        if not m["description"] and s["description"]:
            m["description"] = s["description"]
    return list(merged.values())


SKIP_DOMAINS = ("wikipedia.org", "youtube.com", "youtu.be", "news.ycombinator.com")


def skip_reason(seed: dict) -> str | None:
    """Only secondary links are filtered; primary list entries are always fetched."""
    if not seed["secondary"]:
        return None
    url = canonical_url(seed["url"])
    if any(d in url.split("/")[0] for d in SKIP_DOMAINS):
        return "secondary link to reference/video/discussion site"
    if "/" not in url:
        return "secondary link to a site homepage"
    return None


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--refresh", action="store_true")
    args = parser.parse_args()

    texts = fetch_sources(args.refresh)
    raw = parse_danluu(texts["danluu"]) + parse_jimmyl02(texts["jimmyl02"])
    seeds = merge(raw)
    for s in seeds:
        s["skip"] = skip_reason(s)
    write_jsonl(SEEDS_FILE, seeds)

    print(f"raw entries: {Counter(s['source'] for s in raw)} (secondary links: {sum(s['secondary'] for s in raw)})")
    print(f"unique seeds: {len(seeds)} -> {SEEDS_FILE}")
    print(f"  by source: {Counter('+'.join(s['sources']) for s in seeds)}")
    print(f"  listed only via Wayback: {sum(1 for s in seeds if s['wayback_url'] and all('web.archive.org' in u for u in s['listed_urls']))}")
    print(f"  secondary-only: {sum(s['secondary'] for s in seeds)} (skipped: {sum(bool(s['skip']) for s in seeds)})")
    print(f"  to fetch: {sum(not s['skip'] for s in seeds)}")
    print(f"  danluu categories: {Counter(s['category'] for s in seeds if s['category'])}")


if __name__ == "__main__":
    main()
