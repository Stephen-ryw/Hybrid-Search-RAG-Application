"""Hybrid retrieval (vector + keyword merged in SQL) with optional reranking."""

import sys

from app.db import execute, get_client
from app.embedding import get_embedder

_reranker = None


def embed_query(query: str) -> list[float]:
    return next(iter(get_embedder().query_embed(query))).tolist()


def rerank(query: str, rows: list[dict], k: int) -> list[dict]:
    global _reranker
    from fastembed.rerank.cross_encoder import TextCrossEncoder

    if _reranker is None:
        _reranker = TextCrossEncoder(model_name="Xenova/ms-marco-MiniLM-L-6-v2")
    scores = list(_reranker.rerank(query, [r["content"] for r in rows]))
    ranked = sorted(zip(rows, scores), key=lambda x: x[1], reverse=True)
    return [dict(r, score=float(sc)) for r, sc in ranked[:k]]


def retrieve(
    query: str, k: int = 5, candidates: int = 20, use_rerank: bool = False
) -> list[dict]:
    params = {
        "query_text": query,
        "query_embedding": embed_query(query),
        "match_count": candidates,
    }
    rows = execute(get_client().rpc("hybrid_search", params)).data
    if not rows:
        return []
    if use_rerank:
        return rerank(query, rows, k)
    return rows[:k]


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--rerank"]
    query = " ".join(args) or "What is RAG?"
    results = retrieve(query, use_rerank="--rerank" in sys.argv)
    if not results:
        print("No results")
    for r in results:
        src = r["metadata"].get("source")
        page = r["metadata"].get("page")
        print(f"{r['score']:.4f} | {src} | page {page}")
        print(f"  {r['content'][:200]}\n")
