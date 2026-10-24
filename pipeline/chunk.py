"""
Stage 7: split each indexed document's markdown into passages and index them in a chunk collection.

Chunking follows the document's own structure:
  - blocks are paragraphs; fenced code blocks and tables stay whole
  - a new chunk starts at a heading once the current chunk is long enough (MIN_CHARS), so small sections
    merge with their neighbours instead of becoming tiny chunks
  - a chunk never grows past MAX_CHARS; a single block longer than that is split by sentences
Every chunk is embedded with a short context header (document title, company, date, section path), so a
passage like "we raised the limit to 200" still carries what it is about. The header is not stored in `text`.

Usage:
    python -m pipeline.chunk                       # -> collection incident_chunks_v3
    python -m pipeline.chunk --collection my_chunks --recreate
"""
from __future__ import annotations

import argparse
import os
import re
import statistics
import sys
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from openai import OpenAI  # noqa: E402
from qdrant_client import models  # noqa: E402

from pipeline.build_index import DATASET_FILE, qdrant_client  # noqa: E402
from pipeline.common import DATA_DIR, read_jsonl, write_jsonl  # noqa: E402

CHUNKS_FILE = DATA_DIR / "chunks_v3.jsonl"
MIN_CHARS = 800
MAX_CHARS = 2400
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
SENTENCE_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])")


def blocks_of(markdown: str) -> list[tuple[list[str], str, bool]]:
    """(heading path, block text, starts a new section) for every paragraph / code block / table."""
    blocks, path, buf, in_code = [], [], [], False
    new_section = False

    def flush() -> None:
        nonlocal buf, new_section
        text = "\n".join(buf).strip()
        if text:
            blocks.append((list(path), text, new_section))
            new_section = False
        buf = []

    for line in markdown.splitlines():
        if line.strip().startswith("```"):
            in_code = not in_code
            buf.append(line)
            if not in_code:
                flush()
            continue
        if in_code:
            buf.append(line)
            continue
        m = HEADING_RE.match(line)
        if m:
            flush()
            level, title = len(m.group(1)), m.group(2).strip()
            path = path[: level - 1] + [title]
            new_section = True
            buf.append(line)  # the heading travels with the first block of its section
            continue
        if not line.strip():
            # a table continues across no blank lines; a blank line ends any paragraph
            if buf and not all(HEADING_RE.match(b) for b in buf):
                flush()
            continue
        buf.append(line)
    flush()
    return blocks


def split_long(text: str) -> list[str]:
    parts, cur = [], ""
    for sentence in SENTENCE_RE.split(text):
        if cur and len(cur) + len(sentence) + 1 > MAX_CHARS:
            parts.append(cur)
            cur = sentence
        else:
            cur = f"{cur} {sentence}".strip()
    if cur:
        parts.append(cur)
    # a "sentence" longer than MAX (logs, tables without punctuation): hard cut
    return [p[i: i + MAX_CHARS] for p in parts for i in range(0, len(p), MAX_CHARS)]


def chunk_markdown(markdown: str) -> list[dict]:
    chunks, cur, cur_path = [], [], []

    def flush() -> None:
        nonlocal cur, cur_path
        if cur:
            chunks.append({"heading_path": cur_path, "text": "\n\n".join(cur)})
        cur, cur_path = [], []

    for path, text, starts_section in blocks_of(markdown):
        size = sum(len(t) for t in cur)
        if cur and starts_section and size >= MIN_CHARS:
            flush()
        if len(text) > MAX_CHARS:
            flush()
            for piece in split_long(text):
                chunks.append({"heading_path": path, "text": piece})
            continue
        if cur and size + len(text) > MAX_CHARS:
            flush()
        if not cur:
            cur_path = path
        cur.append(text)
    flush()
    # positions in the source text, for "read around this passage"
    offset = 0
    for i, c in enumerate(chunks):
        probe = c["text"].splitlines()[0][:80]  # first line: blank lines after headings are not preserved
        pos = markdown.find(probe, offset)
        c["chunk_index"], c["char_start"] = i, pos if pos >= 0 else None
        if pos >= 0:
            offset = pos
    return chunks


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--collection", default="incident_chunks_v3")
    parser.add_argument("--recreate", action="store_true")
    parser.add_argument("--batch", type=int, default=16)
    args = parser.parse_args()

    docs = read_jsonl(DATASET_FILE)
    rows = []
    for d in docs:
        date = (d.get("date") or "")[:10]
        for c in chunk_markdown(d["markdown_content"]):
            header = f"{d['title']} — {d['company']}" + (f" ({date})" if date else "")
            if c["heading_path"]:
                header += "\nSection: " + " > ".join(c["heading_path"])
            rows.append({
                "chunk_id": str(uuid5(NAMESPACE_URL, f"{d['doc_id']}#{c['chunk_index']}")),
                "doc_id": d["doc_id"], "doc_point_id": d["qdrant_point_id"], "url": d["url"],
                "title": d["title"], "company": d["company"], "date": d.get("date"),
                "document_kind": d["document_kind"], "incident_categories": d["incident_categories"],
                "chunk_index": c["chunk_index"], "heading_path": c["heading_path"], "char_start": c["char_start"],
                "text": c["text"], "embed_text": f"{header}\n\n{c['text']}",
            })
    write_jsonl(CHUNKS_FILE, rows)
    sizes = [len(r["text"]) for r in rows]
    per_doc = {}
    for r in rows:
        per_doc[r["doc_id"]] = per_doc.get(r["doc_id"], 0) + 1
    print(f"{len(rows)} chunks from {len(docs)} docs | chars median {statistics.median(sizes):.0f} "
          f"p10 {sorted(sizes)[len(sizes) // 10]} p90 {sorted(sizes)[9 * len(sizes) // 10]} max {max(sizes)} | "
          f"chunks per doc median {statistics.median(per_doc.values()):.0f} max {max(per_doc.values())}")

    oai = OpenAI(base_url=os.environ["OPENAI_BASE_URL"], api_key=os.environ["OPENAI_API_KEY"])
    model = os.environ["OPENAI_EMBEDDING_MODEL"]
    vectors = []
    for i in range(0, len(rows), args.batch):
        r = oai.embeddings.create(model=model, input=[row["embed_text"] for row in rows[i: i + args.batch]])
        vectors += [item.embedding for item in r.data]

    client = qdrant_client()
    if args.recreate and client.collection_exists(args.collection):
        client.delete_collection(args.collection)
    if not client.collection_exists(args.collection):
        client.create_collection(args.collection, vectors_config=models.VectorParams(
            size=len(vectors[0]), distance=models.Distance.COSINE))
        for field in ("doc_id", "company", "document_kind", "incident_categories"):
            client.create_payload_index(args.collection, field, models.PayloadSchemaType.KEYWORD, wait=True)
    points = [models.PointStruct(id=row["chunk_id"], vector=vec, payload={k: v for k, v in row.items() if k != "chunk_id"})
              for row, vec in zip(rows, vectors)]
    for i in range(0, len(points), 128):
        client.upsert(args.collection, points=points[i: i + 128], wait=True)
    print(f"upserted {len(points)} chunks into '{args.collection}' | collection size {client.count(args.collection).count}")


if __name__ == "__main__":
    main()
