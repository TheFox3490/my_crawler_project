"""
Search over a collection with several named vectors per document (pipeline/build_index.py --layout aspects).

The query is embedded once and run against each chosen named vector; the ranked lists are merged with
Reciprocal Rank Fusion inside Qdrant (prefetch + FusionQuery). A document that ranks high for any aspect
(summary, symptoms, cause, fix) comes up, without one long vector averaging the aspects together.

Usage:
    api = QdrantSearchAPI.from_env()
    searcher = MultiVectorSearch(api, ["summary", "symptoms", "cause", "fix"])
    response = searcher.search(query_text="postgres stopped accepting writes", limit=10)
"""
from __future__ import annotations

from typing import Optional, Sequence

from qdrant_client import models

from search.qdrant_search_api import KeywordFilterSpec, QdrantSearchAPI, SearchResponse, TextFilterSpec


class MultiVectorSearch:
    def __init__(self, api: QdrantSearchAPI, vectors: Sequence[str], per_vector_limit: int = 40) -> None:
        if not vectors:
            raise ValueError("at least one named vector is required")
        self.api = api
        self.vectors = list(vectors)
        self.per_vector_limit = per_vector_limit

    def search(
        self,
        *,
        query_text: str,
        limit: int = 10,
        keyword_filters: Optional[Sequence[KeywordFilterSpec]] = None,
        text_filters: Optional[Sequence[TextFilterSpec]] = None,
        **_: object,
    ) -> SearchResponse:
        vector = self.api.embed_query(query_text)
        query_filter = self.api.build_filter(keyword_filters=keyword_filters, text_filters=text_filters)
        client, collection = self.api.qdrant_client, self.api.collection_name

        if len(self.vectors) == 1:
            response = client.query_points(collection, query=vector, using=self.vectors[0], query_filter=query_filter,
                                           limit=limit, with_payload=True, with_vectors=False)
            mode = f"dense:{self.vectors[0]}"
        else:
            prefetch = [models.Prefetch(query=vector, using=name, limit=max(self.per_vector_limit, limit),
                                        filter=query_filter) for name in self.vectors]
            response = client.query_points(collection, prefetch=prefetch,
                                           query=models.FusionQuery(fusion=models.Fusion.RRF),
                                           limit=limit, with_payload=True, with_vectors=False)
            mode = "rrf:" + "+".join(self.vectors)

        return SearchResponse(mode=mode, hits=self.api._extract_query_points_hits(response),
                              filter_applied=query_filter is not None, limit=limit, query_text=query_text)
