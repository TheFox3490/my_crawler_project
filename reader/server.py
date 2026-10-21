"""
Tiny r.jina.ai-style HTTP service (stdlib only).

    GET /r/<url>            -> text/markdown: Title / URL Source / Published Time / Markdown Content
    Accept: application/json -> the full read_url() dict

Already have the page? POST it (no fetch, reader.read_html):
    POST /r/<url>  body = the HTML or PDF bytes, Content-Type as the server sent it (charset is honoured)
    POST /r/       body = JSON {"url": "...", "html": "..."}  (like r.jina.ai)

Options as request headers (same names as r.jina.ai where one exists):
    X-Engine: auto | static | browser      X-Target-Selector: <css>      X-Remove-Selector: <css>
    X-Keep-Links: true                     X-No-Cache: true
"""
from __future__ import annotations

import asyncio
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from reader.core import ENGINES, Reader, read_html

MAX_POST_BYTES = 50 * 1024 * 1024


def as_text(result: dict) -> str:
    lines = [f"Title: {result['title'] or ''}", "", f"URL Source: {result['final_url']}", ""]
    if result.get("date"):
        lines += [f"Published Time: {result['date']}", ""]
    if not result["validation"]["ok"]:
        lines += [f"Warning: {', '.join(result['validation']['reasons'])}", ""]
    lines += ["Markdown Content:", result["markdown"]]
    return "\n".join(lines) + "\n"


class _Loop:
    """One asyncio loop in a background thread owns the Reader (HTTP client + browser) for all requests."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.reader = self.run(self._make())

    @staticmethod
    async def _make() -> Reader:
        return Reader()

    def run(self, coro, timeout: float | None = None):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)


def make_handler(loop: _Loop):
    class Handler(BaseHTTPRequestHandler):
        server_version = "local-reader/0.1"

        def _send(self, code: int, body: str, ctype: str) -> None:
            data = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", f"{ctype}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            if self.path in ("/", "/health"):
                return self._send(200, "local reader: GET /r/<url>\n", "text/plain")
            if not self.path.startswith("/r/"):
                return self._send(404, "not found; use /r/<url>\n", "text/plain")
            url = self.path[3:]
            url = re.sub(r"^(https?):/+", r"\1://", url)  # some clients collapse "//"
            if not url:
                return self._send(400, "missing url\n", "text/plain")
            engine = (self.headers.get("X-Engine") or "auto").lower()
            if engine not in ENGINES:
                return self._send(400, f"X-Engine must be one of {ENGINES}\n", "text/plain")
            try:
                result = loop.run(loop.reader.read(url, engine=engine, refresh=self._flag("X-No-Cache"),
                                                   **self._extract_options()), timeout=300)
            except Exception as e:
                return self._send(502, f"error: {type(e).__name__}: {e}\n", "text/plain")
            return self._respond(result)

        def do_POST(self) -> None:  # noqa: N802
            if not (self.path == "/r" or self.path.startswith("/r/")):
                return self._send(404, "not found; POST /r/<url> or /r/\n", "text/plain")
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_POST_BYTES:
                return self._send(413, "body too large\n", "text/plain")
            body = self.rfile.read(length)
            url = re.sub(r"^(https?):/+", r"\1://", self.path[3:])
            ctype = self.headers.get("Content-Type") or ""
            if "application/json" in ctype:
                try:
                    data = json.loads(body or b"{}")
                except ValueError:
                    return self._send(400, "invalid JSON\n", "text/plain")
                url, content, ctype = data.get("url") or url, data.get("html") or "", None
            else:
                content = body
            if not content:
                return self._send(400, "empty body: send the HTML / PDF, or JSON {url, html}\n", "text/plain")
            try:
                result = read_html(content, url, content_type=ctype, **self._extract_options())
            except Exception as e:
                return self._send(500, f"error: {type(e).__name__}: {e}\n", "text/plain")
            return self._respond(result)

        def _flag(self, name: str) -> bool:
            return (self.headers.get(name) or "").lower() in ("1", "true", "yes")

        def _extract_options(self) -> dict:
            return {"target_selector": self.headers.get("X-Target-Selector"),
                    "remove_selector": self.headers.get("X-Remove-Selector"),
                    "keep_links": self._flag("X-Keep-Links")}

        def _respond(self, result: dict) -> None:
            code = 200 if result["validation"]["ok"] else 422
            if "application/json" in (self.headers.get("Accept") or ""):
                return self._send(code, json.dumps(result, ensure_ascii=False, indent=1), "application/json")
            return self._send(code, as_text(result), "text/markdown")

    return Handler


def serve(host: str = "127.0.0.1", port: int = 8787) -> None:
    loop = _Loop()
    httpd = ThreadingHTTPServer((host, port), make_handler(loop))
    print(f"local reader on http://{host}:{port}/r/<url>")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        loop.run(loop.reader.close(), timeout=30)
