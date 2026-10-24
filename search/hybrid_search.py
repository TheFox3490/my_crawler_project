"""
Document search fused from two views of the corpus:
  - document level: named vectors of the summary (see search/multi_search.py)
  - passage level: chunks of the full text (pipeline/chunk.py), grouped by document, best passage each

Each view produces a ranked list of documents; the lists are merged with Reciprocal Rank Fusion
(score = sum of 1 / (k + rank)). Every returned document carries its best matching passage in
payload["best_chunk"], so a reader of the result sees why the document matched without fetching it.

Usage:
    api = QdrantSearchAPI.from_env()                       # QDRANT_COLLECTION = document collection
    searcher = HybridSearch(api, doc_vectors=["full", "summary", "symptoms", "cause", "fix"],
                            chunk_collection="incident_chunks_v3")
    response = searcher.search(query_text="postgres stopped accepting writes", limit=10)
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Optional, Sequence

from qdrant_client import models

from search.qdrant_search_api import KeywordFilterSpec, QdrantSearchAPI, SearchHit, SearchResponse, TextFilterSpec

RRF_K = 60
BM25 = "bm25"
NORMALIZATION_FILE = Path("data/normalization.json")


@lru_cache(maxsize=1)
def _bm25_model():
    from fastembed import SparseTextEmbedding

    return SparseTextEmbedding("Qdrant/bm25")


@lru_cache(maxsize=1)
def _synonyms() -> list[tuple[re.Pattern, list[str]]]:
    """(alias pattern, all names of that technology) from the corpus normalization map, longest aliases first."""
    if not NORMALIZATION_FILE.exists():
        return []
    tech = json.loads(NORMALIZATION_FILE.read_text(encoding="utf-8")).get("tech", {})
    names: dict[str, set[str]] = {}
    for raw, canonical in tech.items():
        if canonical:
            names.setdefault(canonical, {canonical}).add(raw)
    out = []
    for canonical, group in names.items():
        # short aliases are only used if they are distinctive identifiers (e.g. "k8s", "EBS"), not generic words
        for alias in sorted(group, key=len, reverse=True):
            if len(alias) >= 3 and len(alias) <= 40:
                out.append((re.compile(rf"(?<![\w-]){re.escape(alias)}(?![\w-])", re.I), sorted(group, key=len)[:6]))
    return sorted(out, key=lambda x: -len(x[0].pattern))


def expand_query(text: str) -> str:
    """Append other spellings of technologies named in the query (Postgres -> PostgreSQL, ...), for BM25 only."""
    extra: list[str] = []
    for pattern, group in _synonyms():
        if pattern.search(text):
            extra += [g for g in group if g.lower() not in text.lower() and g not in extra]
        if len(extra) >= 12:
            break
    return text + ("\n" + " ".join(extra) if extra else "")


class HybridSearch:
    def __init__(self, api: QdrantSearchAPI, doc_vectors: Sequence[str] | None, chunk_collection: str | None,
                 candidates: int = 40, sparse: bool = False, expand: bool = False) -> None:
        if not doc_vectors and not chunk_collection and not sparse:
            raise ValueError("need document vectors, a chunk collection, or BM25")
        self.api, self.doc_vectors, self.chunk_collection, self.pool_size = api, list(doc_vectors or []), chunk_collection, candidates
        self.sparse, self.expand = sparse, expand

    def _sparse_query(self, query_text: str) -> models.SparseVector:
        text = expand_query(query_text) if self.expand else query_text
        sv = list(_bm25_model().query_embed(text))[0]
        return models.SparseVector(indices=sv.indices.tolist(), values=sv.values.tolist())

    def _doc_ranking(self, vector: list[float], query_filter: Optional[models.Filter]) -> list[SearchHit]:
        client, collection = self.api.qdrant_client, self.api.collection_name
        if len(self.doc_vectors) == 1:
            response = client.query_points(collection, query=vector, using=self.doc_vectors[0], query_filter=query_filter,
                                           limit=self.pool_size, with_payload=True)
        else:
            prefetch = [models.Prefetch(query=vector, using=name, limit=self.pool_size, filter=query_filter)
                        for name in self.doc_vectors]
            response = client.query_points(collection, prefetch=prefetch, query=models.FusionQuery(fusion=models.Fusion.RRF),
                                           limit=self.pool_size, with_payload=True)
        return self.api._extract_query_points_hits(response)

    def _chunk_ranking(self, vector, query_filter: Optional[models.Filter], using: str | None = None) -> list[tuple[str, dict]]:
        """(document point id, best chunk) in rank order; `using`="bm25" for the sparse vector."""
        groups = self.api.qdrant_client.query_points_groups(
            self.chunk_collection, query=vector, using=using, group_by="doc_id", limit=self.pool_size, group_size=1,
            query_filter=query_filter, with_payload=True)
        ranked = []
        for g in groups.groups:
            hit = g.hits[0]
            p = hit.payload or {}
            ranked.append((p["doc_point_id"], {"text": p.get("text"), "heading_path": p.get("heading_path"),
                                               "chunk_index": p.get("chunk_index"), "char_start": p.get("char_start"),
                                               "score": hit.score}))
        return ranked

    def _ranked_lists(self, query_text: str, keyword_filters, text_filters):
        """Every enabled retrieval view as a ranked list of document point ids, plus document hits and best passages."""
        vector = self.api.embed_query(query_text) if (self.doc_vectors or self.chunk_collection) else None
        query_filter = self.api.build_filter(keyword_filters=keyword_filters, text_filters=text_filters)
        # chunks carry only some document fields; text filters on summary fields apply to documents only
        chunk_filter = self.api.build_filter(keyword_filters=keyword_filters) if keyword_filters else None
        lists: dict[str, list[str]] = {}
        docs: dict[str, SearchHit] = {}
        best_chunk: dict[str, dict] = {}
        if self.doc_vectors:
            hits = self._doc_ranking(vector, query_filter)
            lists["dense_doc"] = [h.point_id for h in hits]
            docs.update({h.point_id: h for h in hits})
        if self.chunk_collection:
            ranked = self._chunk_ranking(vector, chunk_filter)
            lists["dense_chunk"] = [pid for pid, _ in ranked]
            best_chunk.update(dict(ranked))
        if self.sparse:
            sparse_vector = self._sparse_query(query_text)
            response = self.api.qdrant_client.query_points(
                self.api.collection_name, query=sparse_vector, using=BM25, query_filter=query_filter,
                limit=self.pool_size, with_payload=True)
            hits = self.api._extract_query_points_hits(response)
            lists["bm25_doc"] = [h.point_id for h in hits]
            for h in hits:
                docs.setdefault(h.point_id, h)
            if self.chunk_collection:
                ranked = self._chunk_ranking(sparse_vector, chunk_filter, BM25)
                lists["bm25_chunk"] = [pid for pid, _ in ranked]
                for pid, chunk in ranked:
                    best_chunk.setdefault(pid, chunk)  # a dense passage match is kept as the better explanation
        return lists, docs, best_chunk, query_filter

    def _hits(self, ids: list[str], docs: dict[str, SearchHit], best_chunk: dict[str, dict],
              score_of, extra_of=None) -> list[SearchHit]:
        missing = [pid for pid in ids if pid not in docs]
        if missing:
            for point in self.api.qdrant_client.retrieve(self.api.collection_name, ids=missing, with_payload=True):
                docs[str(point.id)] = self.api._point_to_hit(point)
        out = []
        for pid in ids:
            if pid not in docs:
                continue  # chunk of a document missing from the document collection
            payload = dict(docs[pid].payload)
            if pid in best_chunk:
                payload["best_chunk"] = best_chunk[pid]
            if extra_of:
                payload.update(extra_of(pid))
            out.append(SearchHit(point_id=pid, payload=payload, score=score_of(pid)))
        return out

    def _mode(self) -> str:
        return "hybrid:" + "+".join(([f"doc[{'/'.join(self.doc_vectors)}]"] if self.doc_vectors else [])
                                    + ([f"chunks[{self.chunk_collection}]"] if self.chunk_collection else [])
                                    + ([f"bm25{'+expand' if self.expand else ''}"] if self.sparse else []))

    def search(self, *, query_text: str, limit: int = 10,
               keyword_filters: Optional[Sequence[KeywordFilterSpec]] = None,
               text_filters: Optional[Sequence[TextFilterSpec]] = None, **_: object) -> SearchResponse:
        """Ranked documents: Reciprocal Rank Fusion of all enabled lists."""
        lists, docs, best_chunk, query_filter = self._ranked_lists(query_text, keyword_filters, text_filters)
        scores: dict[str, float] = {}
        for ranked in lists.values():
            for rank, pid in enumerate(ranked, start=1):
                scores[pid] = scores.get(pid, 0.0) + 1.0 / (RRF_K + rank)
        top = sorted(scores, key=scores.get, reverse=True)[:limit]
        return SearchResponse(mode=self._mode(), hits=self._hits(top, docs, best_chunk, scores.get),
                              filter_applied=query_filter is not None, limit=limit, query_text=query_text)

    def candidates(self, *, query_text: str, per_list: int = 20,
                   keyword_filters: Optional[Sequence[KeywordFilterSpec]] = None,
                   text_filters: Optional[Sequence[TextFilterSpec]] = None) -> list[SearchHit]:
        """
        Candidates for a reranker: the union of the top `per_list` of every list, in RRF order. Each hit
        records which lists found it (payload["found_by"]); the order matters less, since a reranker re-scores.
        """
        lists, docs, best_chunk, _ = self._ranked_lists(query_text, keyword_filters, text_filters)
        scores: dict[str, float] = {}
        found_by: dict[str, list[str]] = {}
        for name, ranked in lists.items():
            for rank, pid in enumerate(ranked[:per_list], start=1):
                scores[pid] = scores.get(pid, 0.0) + 1.0 / (RRF_K + rank)
                found_by.setdefault(pid, []).append(name)
        ids = sorted(scores, key=scores.get, reverse=True)
        return self._hits(ids, docs, best_chunk, scores.get, lambda pid: {"found_by": found_by[pid]})
