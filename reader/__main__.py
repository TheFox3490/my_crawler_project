"""
    python -m reader <url> [--engine auto|static|browser] [--target-selector CSS] [--remove-selector CSS]
                           [--keep-links] [--json] [--no-cache] [--refresh]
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
    p.add_argument("url")
    p.add_argument("--engine", default="auto", choices=["auto", "static", "browser"])
    p.add_argument("--target-selector")
    p.add_argument("--remove-selector")
    p.add_argument("--keep-links", action="store_true")
    p.add_argument("--json", action="store_true", help="print the whole result dict")
    p.add_argument("--no-cache", action="store_true", help="neither read nor write the disk cache")
    p.add_argument("--refresh", action="store_true", help="refetch, then update the cache")
    p.add_argument("--proxy", help="e.g. socks5://127.0.0.1:1081")
    a = p.parse_args(argv)

    from reader.core import read_url
    from reader.server import as_text

    with contextlib.redirect_stdout(sys.stderr):  # keep browser logs out of the output
        result = read_url(a.url, a.engine, a.target_selector, a.remove_selector, a.keep_links,
                          cache=not a.no_cache, refresh=a.refresh, proxy=a.proxy)
    print(json.dumps(result, ensure_ascii=False, indent=1) if a.json else as_text(result), end="")
    return 0 if result["validation"]["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
