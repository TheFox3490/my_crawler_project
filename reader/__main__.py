"""
    python -m reader <url> [--engine auto|static|browser] [--target-selector CSS] [--remove-selector CSS]
                           [--keep-links] [--json] [--no-cache] [--refresh]
    python -m reader --html-file page.html [<url>] [--content-type TYPE]   # saved HTML or PDF, no network
    python -m reader serve [--host 127.0.0.1] [--port 8787]
"""
from __future__ import annotations

import argparse
import contextlib
import json
import sys


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    if argv[:1] == ["serve"]:
        p = argparse.ArgumentParser(prog="python -m reader serve")
        p.add_argument("--host", default="127.0.0.1")
        p.add_argument("--port", type=int, default=8787)
        a = p.parse_args(argv[1:])
        from reader.server import serve
        serve(a.host, a.port)
        return 0

    p = argparse.ArgumentParser(prog="python -m reader", description="URL -> clean markdown, no LLM")
    p.add_argument("url", nargs="?", default="", help="page to read; with --html-file, the page's address (optional)")
    p.add_argument("--html-file", help="read this saved HTML / PDF file instead of fetching ('-' = stdin)")
    p.add_argument("--content-type", help="with --html-file: e.g. 'text/html; charset=windows-1251'")
    p.add_argument("--engine", default="auto", choices=["auto", "static", "browser"])
    p.add_argument("--target-selector")
    p.add_argument("--remove-selector")
    p.add_argument("--keep-links", action="store_true")
    p.add_argument("--json", action="store_true", help="print the whole result dict")
    p.add_argument("--no-cache", action="store_true", help="neither read nor write the disk cache")
    p.add_argument("--refresh", action="store_true", help="refetch, then update the cache")
    p.add_argument("--proxy", help="e.g. socks5://127.0.0.1:1081")
    a = p.parse_args(argv)
    if not a.url and not a.html_file:
        p.error("a URL or --html-file is required")

    from reader.core import read_html, read_url
    from reader.server import as_text

    if a.html_file:
        content = sys.stdin.buffer.read() if a.html_file == "-" else open(a.html_file, "rb").read()
        result = read_html(content, a.url, a.target_selector, a.remove_selector, a.keep_links,
                           content_type=a.content_type)
    else:
        with contextlib.redirect_stdout(sys.stderr):  # keep browser logs out of the output
            result = read_url(a.url, a.engine, a.target_selector, a.remove_selector, a.keep_links,
                              cache=not a.no_cache, refresh=a.refresh, proxy=a.proxy)
    print(json.dumps(result, ensure_ascii=False, indent=1) if a.json else as_text(result), end="")
    return 0 if result["validation"]["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
