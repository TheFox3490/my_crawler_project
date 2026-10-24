"""
Disk cache of fetched pages, keyed by (engine, URL). Extraction is cheap and deterministic, so only
fetches are cached: changing extraction options or code re-uses the cached HTML.

Location: $READER_CACHE_DIR, else .reader_cache/ in the working directory. One JSON file per entry.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path


# bump when a fetch-side change makes old entries wrong (v2: legacy-encoding pages were stored as U+FFFD text)
CACHE_VERSION = 2


class DiskCache:
    def __init__(self, directory: str | Path | None = None, max_age: float | None = None) -> None:
        self.dir = Path(directory or os.environ.get("READER_CACHE_DIR") or ".reader_cache")
        self.max_age = max_age  # seconds; None = entries never expire

    def _path(self, engine: str, url: str) -> Path:
        key = hashlib.sha256(f"v{CACHE_VERSION}\n{engine}\n{url}".encode("utf-8")).hexdigest()
        return self.dir / key[:2] / f"{key}.json"

    def get(self, engine: str, url: str) -> dict | None:
        path = self._path(engine, url)
        if not path.exists():
            return None
        if self.max_age is not None and time.time() - path.stat().st_mtime > self.max_age:
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def set(self, engine: str, url: str, value: dict) -> None:
        path = self._path(engine, url)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
