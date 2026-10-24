"""
The search the agent uses: hybrid candidates (search/hybrid_search.py) re-scored by a cross-encoder.

1. HybridSearch.candidates(): union of the top `per_list` of four lists (dense and BM25, over documents and
   over passage chunks), each candidate with its best matching passage
2. the `pool` best of them by RRF are reranked on "title + summary fields + best passage"
3. the reranker score is calibrated well enough to say "no match": on the eval set a best score below
   NO_MATCH_THRESHOLD separated out-of-corpus questions from answerable ones with AUC 0.999

Reranking only the RRF top-20 instead of all ~45 candidates gave the same hit@1 (0.991) and the same
threshold separation on eval/questions.jsonl (simulated from eval/results/rerank2_20261024T085850Z.json).

Usage:
    searcher = RerankedSearch.from_env()      # QDRANT_COLLECTION, QDRANT_CHUNK_COLLECTION
    results = searcher.search("autoscaler added 1000 instances, provisioning service hit an OS limit")
"""
from __future__ import annotations

import os
from typing import Optional, Sequence

from search.hybrid_search import HybridSearch
from search.qdrant_search_api import KeywordFilterSpec, QdrantSearchAPI, SearchHit
from search.rerank import rerank_with_usage

DOC_VECTORS = ["full", "summary", "symptoms", "cause", "fix"]
RERANK_MODEL = "voyageai/rerank-2.5"
NO_MATCH_THRESHOLD = 0.70   # best separating threshold on the eval set was 0.707
WEAK_THRESHOLD = 0.55


def rerank_text(payload: dict) -> str:
    """What the reranker reads: title, company, summary fields and the best matching passage."""
    header = f"{payload.get('title') or payload.get('name') or ''} ({payload.get('company') or 'unknown'})"
    summary = payload.get("embedding_text") or ""
    chunk = (payload.get("best_chunk") or {}).get("text") or ""
    return f"{header}\n{summary}" + (f"\n\nRelevant passage:\n{chunk}" if chunk else "")


def match_label(score: float) -> str:
    return "strong" if score >= NO_MATCH_THRESHOLD else "possible" if score >= WEAK_THRESHOLD else "weak"


class RerankedSearch:
    def __init__(self, hybrid: HybridSearch, model: str = RERANK_MODEL, pool: int = 20, per_list: int = 20) -> None:
        self.hybrid, self.model, self.pool, self.per_list = hybrid, model, pool, per_list

    @classmethod
    def from_env(cls, **kwargs) -> "RerankedSearch":
        api = QdrantSearchAPI.from_env()
        chunks = os.getenv("QDRANT_CHUNK_COLLECTION", "incident_chunks_v4")
        return cls(HybridSearch(api, DOC_VECTORS, chunks, sparse=True), **kwargs)

    @property
    def api(self) -> QdrantSearchAPI:
        return self.hybrid.api

    def search(self, query_text: str, limit: int = 5,
               keyword_filters: Optional[Sequence[KeywordFilterSpec]] = None) -> list[SearchHit]:
        """Top `limit` documents by reranker score; SearchHit.score is that score, payload["match"] its label."""
        candidates = self.hybrid.candidates(query_text=query_text, per_list=self.per_list,
                                            keyword_filters=keyword_filters)
        return self.rerank_candidates(query_text, candidates, limit)[0]

    def rerank_candidates(self, query_text: str, candidates: list[SearchHit],
                          limit: int = 5) -> tuple[list[SearchHit], int]:
        """
        The second half of search(), split out so callers can lock Qdrant access around the first half only.
        Returns (hits, reranker tokens billed).
        """
        candidates = candidates[: self.pool]
        if not candidates:
            return [], 0
        scores, tokens = rerank_with_usage(self.model, query_text, [rerank_text(h.payload) for h in candidates])
        ranked = sorted(zip(candidates, scores), key=lambda pair: -pair[1])[:limit]
        return [SearchHit(point_id=h.point_id, payload={**h.payload, "match": match_label(s)}, score=s)
                for h, s in ranked], tokens
