"""One shared embedding model per process (it is memory-heavy)."""

from functools import lru_cache

from app.config import get_settings


@lru_cache
def get_embedder():
    from fastembed import TextEmbedding

    return TextEmbedding(model_name=get_settings().embedding_model)
