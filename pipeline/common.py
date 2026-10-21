"""Shared helpers for the per-document pipeline (data/docs/<doc_id>/...)."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Iterable

DATA_DIR = Path("data")
DOCS_DIR = DATA_DIR / "docs"
SEEDS_FILE = DATA_DIR / "seeds.jsonl"

_WAYBACK_RE = re.compile(r"^https?://web\.archive\.org/web/(\d+)[a-z_]*/(.+)$", re.I)


def split_wayback(url: str) -> tuple[str, str | None]:
    """Returns (original_url, wayback_url_or_None)."""
    m = _WAYBACK_RE.match(url.strip())
    if not m:
        return url.strip(), None
    original = m.group(2)
    if not re.match(r"^https?://", original):
        original = "http://" + original
    return original, url.strip()


def canonical_url(url: str) -> str:
    """Key for de-duplication: no scheme, no www, no fragment, no trailing slash, wayback unwrapped."""
    original, _ = split_wayback(url)
    original = original.split("#")[0]
    original = re.sub(r"^https?://(www\.)?", "", original, flags=re.I)
    return original.rstrip("/").lower()


def doc_id_for(url: str) -> str:
    return hashlib.sha1(canonical_url(url).encode("utf-8")).hexdigest()[:12]


def doc_dir(doc_id: str) -> Path:
    return DOCS_DIR / doc_id


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def write_jsonl(path: Path, rows: Iterable[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def read_json(path: Path, default: Any = None) -> Any:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")
