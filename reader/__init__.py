"""Local "Jina Reader": URL -> clean markdown + metadata, deterministic, no LLM. See README ("Local reader")."""
from reader.core import Reader, aread_url, read_html, read_url
from reader.rules import rule

__all__ = ["Reader", "aread_url", "read_html", "read_url", "rule"]
