"""Ingestion: load -> chunk -> embed -> store. Idempotent, with rollback on failure.

A document is stored as status='processing' while its chunks are written and only
flipped to 'ready' when everything succeeded, so a crash never leaves a document
that blocks re-ingestion.
"""

import hashlib
import logging
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import tiktoken

from app.db import execute, get_client
from app.embedding import get_embedder
from app.loaders import SUPPORTED, load_file, load_source

log = logging.getLogger("rag")

CHUNK_TOKENS = 300
OVERLAP_TOKENS = 50
EMBED_BATCH = 64
INSERT_BATCH = 100


@lru_cache
def get_encoder():
    return tiktoken.get_encoding("cl100k_base")


def chunk_text(text: str) -> list[str]:
    enc = get_encoder()
    tokens = enc.encode(text)
    step = CHUNK_TOKENS - OVERLAP_TOKENS
    chunks = []
    for start in range(0, len(tokens), step):
        window = tokens[start : start + CHUNK_TOKENS]
        piece = enc.decode(window).strip()
        if piece:
            chunks.append(piece)
        if start + CHUNK_TOKENS >= len(tokens):
            break
    return chunks


_NUMBERED_REF = re.compile(r"^\s*\[\d+\]\s+\S", re.MULTILINE)
_LEADERS = re.compile(r"(?:\.\s?){5,}")
_VENUE_MARKERS = (
    "Proceedings of",
    "arXiv preprint",
    "Advances in Neural Information Processing Systems",
    "Journal of",
    "Conference on",
    "Association for Computational Linguistics",
    "doi:",
    "ISBN",
    "Retrieved",
    "Archived from the original",
    "↑",
)


def is_junk(piece: str) -> bool:
    """True for chunks that are bibliography, table of contents or stray headers."""
    if len(piece.strip()) < 60:
        return True
    if len(_NUMBERED_REF.findall(piece)) >= 3:
        return True
    if len(_LEADERS.findall(piece)) >= 2:
        return True
    return sum(piece.count(m) for m in _VENUE_MARKERS) >= 4


def already_ingested(content_hash: str) -> bool:
    sb = get_client()
    rows = execute(
        sb.table("documents").select("id,status").eq("content_hash", content_hash)
    ).data
    if not rows:
        return False
    if rows[0]["status"] == "ready":
        return True
    # A previous run died halfway: remove the leftover so this run can retry.
    execute(sb.table("documents").delete().eq("id", rows[0]["id"]))
    return False


def ingest_pages(source: str, content_hash: str, pages) -> str:
    sb = get_client()
    rows = []
    for page, text in pages:
        for piece in chunk_text(text):
            if is_junk(piece):
                continue
            rows.append(
                {"content": piece, "metadata": {"source": source, "page": page}}
            )
    if not rows:
        return "skipped (no text found)"

    doc = execute(
        sb.table("documents").insert(
            {"source": source, "content_hash": content_hash, "status": "processing"}
        )
    ).data[0]

    try:
        texts = [r["content"] for r in rows]
        vectors = [
            v.tolist() for v in get_embedder().embed(texts, batch_size=EMBED_BATCH)
        ]
        for i, (row, vec) in enumerate(zip(rows, vectors)):
            row.update(document_id=doc["id"], chunk_index=i, embedding=vec)
        for i in range(0, len(rows), INSERT_BATCH):
            execute(sb.table("chunks").insert(rows[i : i + INSERT_BATCH]))
        execute(sb.table("documents").update({"status": "ready"}).eq("id", doc["id"]))
    except Exception:
        try:
            execute(sb.table("documents").delete().eq("id", doc["id"]))
        except Exception:
            log.exception("rollback failed for document %s", doc["id"])
        raise

    # replace-by-source: drop older versions of this source now that the new one is ready
    execute(
        sb.table("documents")
        .delete()
        .eq("source", source)
        .eq("status", "ready")
        .neq("id", doc["id"])
    )
    return f"ingested {len(rows)} chunks"


def ingest_file(path: Path) -> str:
    content_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    if already_ingested(content_hash):
        return "skipped (already ingested)"
    return ingest_pages(path.name, content_hash, load_file(path))


def ingest_url(url: str) -> str:
    pages = load_source(url)
    full_text = "".join(t for _, t in pages)
    content_hash = hashlib.sha256(full_text.encode("utf-8")).hexdigest()
    if already_ingested(content_hash):
        return "skipped (already ingested)"
    return ingest_pages(url, content_hash, pages)


def cleanup_stale_documents(max_age_minutes: int = 60) -> int:
    """Delete documents stuck in 'processing' (e.g. the process died mid-ingest)."""
    cutoff = (
        datetime.now(timezone.utc) - timedelta(minutes=max_age_minutes)
    ).isoformat()
    res = execute(
        get_client()
        .table("documents")
        .delete()
        .neq("status", "ready")
        .lt("created_at", cutoff)
    )
    return len(res.data or [])


def run(name: str, fn, target) -> None:
    try:
        print(f"{name}: {fn(target)}")
    except Exception as e:
        print(f"{name}: FAILED ({e})")


def main() -> None:
    args = sys.argv[1:] or ["data"]
    if "--list" in args:
        i = args.index("--list")
        lines = Path(args[i + 1]).read_text(encoding="utf-8").splitlines()
        urls = [l.strip() for l in lines if l.strip() and not l.startswith("#")]
        args = args[:i] + urls + args[i + 2 :]

    for arg in args:
        if arg.startswith(("http://", "https://")):
            run(arg, ingest_url, arg)
            time.sleep(3)  # be polite to arXiv and other servers
            continue
        p = Path(arg)
        files = (
            [p]
            if p.is_file()
            else sorted(x for x in p.rglob("*") if x.suffix.lower() in SUPPORTED)
        )
        if not files:
            print(f"{arg}: no supported files found")
        for f in files:
            run(f.name, ingest_file, f)


if __name__ == "__main__":
    main()
