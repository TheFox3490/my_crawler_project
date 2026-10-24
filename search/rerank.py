"""Cross-encoder reranking through the provider's /rerank endpoint (Voyage, Cohere, Qwen rerankers)."""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request


def rerank(model: str, query: str, documents: list[str], retries: int = 3) -> list[float]:
    """Returns one relevance score per document, in the input order."""
    return rerank_with_usage(model, query, documents, retries)[0]


def rerank_with_usage(model: str, query: str, documents: list[str], retries: int = 3) -> tuple[list[float], int]:
    """(one relevance score per document in the input order, billed tokens). The response has no cost field."""
    base = os.environ["OPENAI_BASE_URL"].rstrip("/")
    body = json.dumps({"model": model, "query": query, "documents": documents, "top_n": len(documents)}).encode()
    request = urllib.request.Request(
        base + "/rerank",
        data=body,
        headers={"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"], "Content-Type": "application/json"},
    )
    for attempt in range(retries):
        try:
            response = json.load(urllib.request.urlopen(request, timeout=120))
            scores = [0.0] * len(documents)
            for item in response.get("results") or response.get("data") or []:
                scores[item["index"]] = float(item.get("relevance_score", item.get("score", 0.0)))
            return scores, int((response.get("usage") or {}).get("total_tokens") or 0)
        except (urllib.error.URLError, TimeoutError):
            if attempt == retries - 1:
                raise
            time.sleep(2 * (attempt + 1))
    return [], 0
