"""
Universality smoke suite: pages of different kinds, no reference text, structural checks only.

Each entry: kind, URL, expectations (minimum main-text chars, minimum headings, ...). The run prints one
row per page: engine, extraction mode, time, size, headings / list items / table rows, junk markers found
(cookie and share widgets, wiki edit links, glued emphasis) and which expectations failed.

    python -m reader.suite                 # all
    python -m reader.suite --kind wiki pdf # some kinds
    python -m reader.suite --save out_dir  # also write each page's markdown
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import re
import sys
import time
from pathlib import Path

SUITE: list[tuple[str, str, dict]] = [
    # encyclopedias: long structured articles, footnotes, edit links, infoboxes
    ("wiki", "https://ru.wikipedia.org/wiki/%D0%98%D0%BD%D1%82%D0%B5%D1%80%D0%BA%D0%BE%D1%81%D0%BC%D0%BE%D1%81",
     {"chars": 15000, "headings": 8}),
    ("wiki", "https://ru.wikipedia.org/wiki/%D0%9D%D0%B5%D0%B9%D1%80%D0%BE%D0%BD%D0%BD%D0%B0%D1%8F_%D1%81%D0%B5%D1%82%D1%8C",
     {"chars": 30000, "headings": 30}),
    ("wiki", "https://en.wikipedia.org/wiki/Site_reliability_engineering", {"chars": 5000, "headings": 8}),
    ("wiki", "https://en.wikipedia.org/wiki/List_of_tallest_buildings", {"chars": 10000, "tables": 50}),
    # Russian tech media: table layouts, ads between sections, multi-section reviews
    ("media-ru", "https://3dnews.ru/977025/obzor-protsessora-intel-core-i99900k-like-a-boss",
     {"chars": 40000, "headings": 10, "tables": 10}),
    ("media-ru", "https://3dnews.ru/1020505/obzor-videokarti-nvidia-geforce-rtx-3080-chast-1",
     {"chars": 40000, "headings": 5, "tables": 30}),
    ("media-ru", "https://overclockers.ru/lab/show/119351/retrokloking-istoriya-super-hedt", {"chars": 25000, "headings": 8}),
    ("media-ru", "https://habr.com/ru/articles/519054/", {"chars": 3000}),
    ("media-ru", "https://www.ixbt.com/live/science/kogda-to-nas-bylo-shestero-pochemu-homo-sapiens-ostalsya-edinstvennym-vidom-cheloveka-na-zemle.html",
     {"chars": 3000}),
    ("news-ru", "https://www.kommersant.ru/doc/9044293", {"chars": 1000}),
    ("news-ru", "https://lenta.ru/articles/2026/10/21/prisons/", {"chars": 3000}),
    # English blogs / postmortems (the corpus this reader was built for)
    ("blog", "https://blog.cloudflare.com/cloudflare-outage-on-june-21-2022/", {"chars": 8000, "headings": 5}),
    ("blog", "https://googleblog.blogspot.com/2009/01/this-site-may-harm-your-computer-on.html", {"chars": 3000}),
    ("blog", "https://engineering.fb.com/2021/10/05/networking-traffic/outage-details/", {"chars": 5000}),
    ("blog", "https://paulgraham.com/greatwork.html", {"chars": 50000}),  # 1990s table layout, <br> paragraphs
    ("blog", "https://danluu.com/postmortem-lessons/", {"chars": 5000}),
    # documentation: code blocks, admonitions, deep navigation
    ("docs", "https://docs.python.org/3/library/asyncio-task.html", {"chars": 30000, "headings": 15}),
    ("docs", "https://developer.mozilla.org/en-US/docs/Web/HTTP/Status/429", {"chars": 800}),
    ("docs", "https://kubernetes.io/docs/concepts/workloads/pods/", {"chars": 8000, "headings": 5}),
    ("docs", "https://requests.readthedocs.io/en/latest/user/quickstart/", {"chars": 10000, "headings": 10}),
    # code hosting / Q&A / forums
    ("code", "https://github.com/psf/requests", {"chars": 1500}),
    ("code", "https://github.com/valvesoftware/steam-for-linux/issues/3671", {"chars": 2000}),
    # Stack Overflow answers non-browsers and headless browsers with a bot wall (403 / challenge): the
    # reader must report it, not get around it
    ("qa", "https://stackoverflow.com/questions/231767/what-does-the-yield-keyword-do-in-python", {"blocked": True}),
    ("forum", "https://news.ycombinator.com/item?id=8863", {"chars": 10000}),  # nested-table layout, comments
    # status pages (domain rule for Google)
    ("status", "https://status.cloud.google.com/incident/compute/16007", {"chars": 5000}),
    ("status", "https://status.discordapp.com/incidents/dj3l6lw926kl", {"chars": 1000}),  # Atlassian Statuspage
    # JavaScript apps
    ("spa", "https://bsky.app/profile/bsky.app", {"chars": 2000, "engine": "browser"}),
    ("spa", "https://www.figma.com/community", {"chars": 1000, "engine": "browser"}),
    ("spa", "https://react.dev/learn", {"chars": 8000, "headings": 8}),
    # PDFs and paper landing pages
    ("pdf", "https://arxiv.org/pdf/1706.03762", {"chars": 30000, "mode": "pdf"}),
    ("pdf", "https://assets.publishing.service.gov.uk/media/604f423be90e077fdf88493f/Boeing_737-8K5_G-TAWG_04-21.pdf",
     {"chars": 8000, "mode": "pdf"}),
    ("paper", "https://arxiv.org/abs/1706.03762", {"chars": 800}),
]

JUNK = {
    "cookie": re.compile(r"\b(?:accept (?:all )?cookies|cookie (?:policy|settings)|we use cookies|используем (?:файлы )?cookie)", re.I),
    "share": re.compile(r"(?m)^(?:share|поделиться)(?: on| в)?\b", re.I),
    "wiki-edit": re.compile(r"\[(?:править|edit)(?: \| [^\]]+)?\]", re.I),
    "glued-emph": re.compile(r"[A-Za-zА-Яа-яЁё0-9]\*\*[A-Za-zА-Яа-яЁё]"),
    "subscribe": re.compile(r"\b(?:subscribe to (?:our|the) newsletter|подпишитесь на)", re.I),
}


def stats(md: str) -> dict:
    lines = md.split("\n")
    return {"chars": len(md), "headings": sum(l.startswith("#") for l in lines),
            "lists": sum(bool(re.match(r"\s*(?:[-*+]|\d+\.) ", l)) for l in lines),
            "tables": sum(l.startswith("|") for l in lines),
            "junk": [k for k, rx in JUNK.items() if rx.search(md)]}


def check(result: dict, s: dict, expect: dict) -> list[str]:
    if expect.get("blocked"):
        return [] if not result["validation"]["ok"] else ["expected a reported bot wall"]
    failed = []
    for key in ("chars", "headings", "tables"):
        if key in expect and s[key] < expect[key]:
            failed.append(f"{key}<{expect[key]}")
    if "engine" in expect and result["engine_used"] != expect["engine"]:
        failed.append(f"engine!={expect['engine']}")
    if "mode" in expect and result["validation"]["mode"] != expect["mode"]:
        failed.append(f"mode!={expect['mode']}")
    if not result["validation"]["ok"]:
        failed.append("invalid:" + ",".join(result["validation"]["reasons"]))
    return failed


async def run(entries, save: Path | None, refresh: bool) -> int:
    from reader.core import Reader

    bad = 0
    print(f"{'kind':<9}{'engine':<8}{'mode':<14}{'sec':>5}{'chars':>8}{'h':>4}{'li':>5}{'tbl':>5}  junk / failed  url")
    async with Reader() as reader:
        for i, (kind, url, expect) in enumerate(entries):
            t = time.time()
            with contextlib.redirect_stdout(sys.stderr):
                try:
                    r = await reader.read(url, refresh=refresh)
                except Exception as e:
                    print(f"{kind:<9}ERROR {type(e).__name__}: {e} {url}")
                    bad += 1
                    continue
            s = stats(r["markdown"])
            failed = check(r, s, expect)
            bad += bool(failed)
            notes = ",".join(s["junk"] + failed) or "ok"
            print(f"{kind:<9}{r['engine_used']:<8}{r['validation']['mode']:<14}{time.time() - t:>5.1f}{s['chars']:>8}"
                  f"{s['headings']:>4}{s['lists']:>5}{s['tables']:>5}  {notes}  {url[:80]}")
            if save:
                save.mkdir(parents=True, exist_ok=True)
                (save / f"{i:02d}_{kind}.md").write_text(f"<!-- {url} -->\n" + r["markdown"], encoding="utf-8")
    print(f"\n{len(entries) - bad}/{len(entries)} pages met expectations")
    return bad


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--kind", nargs="+")
    p.add_argument("--save", type=Path)
    p.add_argument("--refresh", action="store_true")
    a = p.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    entries = [e for e in SUITE if not a.kind or e[0] in a.kind]
    sys.exit(1 if asyncio.run(run(entries, a.save, a.refresh)) else 0)


if __name__ == "__main__":
    main()
