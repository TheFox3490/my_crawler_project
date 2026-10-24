"""
Stage 8: copy the dense collections and add a BM25 sparse vector to every point.

Dense vectors are copied from the source collections (no re-embedding). BM25 term weights come from
fastembed's "Qdrant/bm25" (tokenize, stem, drop stopwords, saturated term frequency); Qdrant applies IDF at
query time (Modifier.IDF), so adding documents later keeps the weights correct.

Indexed text:
  documents: title, company, summary fields, key terms, technologies (canonical and as written)
  chunks:    the chunk text with its context header

Usage:
    python -m pipeline.add_sparse     # incident_documents_v3 -> v4, incident_chunks_v3 -> v4
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from fastembed import SparseTextEmbedding  # noqa: E402
from qdrant_client import models  # noqa: E402

from pipeline.build_index import qdrant_client  # noqa: E402

BM25 = "bm25"


def doc_bm25_text(p: dict) -> str:
    parts = [p.get("title"), p.get("company"), p.get("company_raw"), p.get("short_description"), p.get("symptoms"),
             p.get("root_cause"), p.get("resolution"), p.get("lessons_learned"),
             " ".join(p.get("key_terms") or []), " ".join(p.get("tech_stack") or []),
             " ".join(p.get("tech_stack_raw") or [])]
    return "\n".join(x for x in parts if x)


def copy_with_sparse(client, source: str, target: str, text_of, model: SparseTextEmbedding) -> int:
    info = client.get_collection(source)
    dense = info.config.params.vectors
    points, offset = [], None
    while True:
        batch, offset = client.scroll(source, limit=256, offset=offset, with_payload=True, with_vectors=True)
        points += batch
        if offset is None:
            break
    sparse = list(model.embed([text_of(p.payload) for p in points], batch_size=64))

    if client.collection_exists(target):
        client.delete_collection(target)
    client.create_collection(target, vectors_config=dense,
                             sparse_vectors_config={BM25: models.SparseVectorParams(modifier=models.Modifier.IDF)})
    for field, schema in (info.payload_schema or {}).items():
        client.create_payload_index(target, field, schema.data_type if schema.params is None else schema.params, wait=True)

    out = []
    for p, sv in zip(points, sparse):
        vec = dict(p.vector) if isinstance(p.vector, dict) else {"": p.vector}
        vec = {k: v for k, v in vec.items() if k}  # unnamed dense vector stays unnamed below
        sparse_vec = models.SparseVector(indices=sv.indices.tolist(), values=sv.values.tolist())
        vector = {**vec, BM25: sparse_vec} if vec else {"": p.vector, BM25: sparse_vec}
        out.append(models.PointStruct(id=p.id, vector=vector, payload=p.payload))
    for i in range(0, len(out), 128):
        client.upsert(target, points=out[i: i + 128], wait=True)
    return client.count(target).count


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--docs", nargs=2, default=["incident_documents_v3", "incident_documents_v4"], metavar=("SRC", "DST"))
    parser.add_argument("--chunks", nargs=2, default=["incident_chunks_v3", "incident_chunks_v4"], metavar=("SRC", "DST"))
    args = parser.parse_args()
    client = qdrant_client()
    model = SparseTextEmbedding("Qdrant/bm25")
    print("docs:", args.docs[1], copy_with_sparse(client, *args.docs, doc_bm25_text, model))
    print("chunks:", args.chunks[1], copy_with_sparse(client, *args.chunks, lambda p: p.get("embed_text") or p.get("text", ""), model))


if __name__ == "__main__":
    main()
