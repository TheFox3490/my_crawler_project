"""
Copy collections from Qdrant local mode (QDRANT_LOCAL_PATH) to a Qdrant server (QDRANT_URL), as they are:
the same named dense vectors, sparse vectors (with their IDF modifier), payloads and payload indexes.

Usage:
    docker compose up -d qdrant
    python -m pipeline.migrate_qdrant                                  # the collections the agent uses
    python -m pipeline.migrate_qdrant --collections incident_documents_v4 incident_chunks_v4 --recreate
    # a remote server through an SSH tunnel (ssh -N -L 16333:127.0.0.1:6340 srv), smaller batches:
    python -m pipeline.migrate_qdrant --url http://127.0.0.1:16333 --batch 32 --recreate
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from qdrant_client import QdrantClient, models  # noqa: E402

# indexes the agent filters on; local mode does not keep payload index definitions
KEYWORD_INDEXES = ("company", "document_kind", "incident_categories", "doc_id", "doc_point_id")


def migrate(src: QdrantClient, dst: QdrantClient, name: str, recreate: bool, batch: int) -> None:
    params = src.get_collection(name).config.params
    if dst.collection_exists(name):
        if not recreate:
            print(f"{name}: exists on the server, skipped (use --recreate)")
            return
        dst.delete_collection(name)
    dst.create_collection(name, vectors_config=params.vectors, sparse_vectors_config=params.sparse_vectors)

    copied, offset = 0, None
    while True:
        points, offset = src.scroll(name, limit=batch, offset=offset, with_payload=True, with_vectors=True)
        if points:
            dst.upsert(name, points=[models.PointStruct(id=p.id, vector=p.vector, payload=p.payload) for p in points],
                       wait=True)
            copied += len(points)
        if offset is None:
            break

    sample = src.scroll(name, limit=50, with_payload=True)[0]
    fields = {k for p in sample for k in (p.payload or {})}
    for field in KEYWORD_INDEXES:
        if field in fields:
            dst.create_payload_index(name, field, models.PayloadSchemaType.KEYWORD, wait=True)
    print(f"{name}: copied {copied} points, server count {dst.count(name).count}, "
          f"indexes {sorted(set(KEYWORD_INDEXES) & fields)}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--collections", nargs="+",
                        default=[os.getenv("QDRANT_COLLECTION", "incident_documents_v4"),
                                 os.getenv("QDRANT_CHUNK_COLLECTION", "incident_chunks_v4")])
    parser.add_argument("--local-path", default=os.getenv("QDRANT_LOCAL_PATH", "qdrant_local_data"))
    parser.add_argument("--url", default=os.getenv("QDRANT_URL") or "http://127.0.0.1:6333")
    parser.add_argument("--recreate", action="store_true")
    parser.add_argument("--batch", type=int, default=256)
    parser.add_argument("--timeout", type=int, default=120,
                        help="seconds per request; a batch carries full documents, slow over an SSH tunnel")
    args = parser.parse_args()

    src = QdrantClient(path=args.local_path)
    dst = QdrantClient(url=args.url, api_key=os.getenv("QDRANT_API_KEY") or None, timeout=args.timeout)
    for name in args.collections:
        migrate(src, dst, name, args.recreate, args.batch)


if __name__ == "__main__":
    main()
