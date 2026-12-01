"""Text embeddings behind a small interface (local ONNX model by default)."""

from __future__ import annotations

from functools import lru_cache
from typing import Protocol

from app.core.config import settings
from app.models.document import EMBEDDING_DIM


class Embedder(Protocol):
    model_name: str
    dim: int

    def embed_passages(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class FastEmbedEmbedder:
    """
    fastembed runs the model with ONNX Runtime on CPU: no API key, no
    PyTorch. ``passage_embed`` / ``query_embed`` apply the model's own
    query/passage conventions.
    """

    def __init__(self, model_name: str, cache_dir: str | None = None, batch_size: int = 32) -> None:
        from fastembed import TextEmbedding

        self.model_name = model_name
        self._batch_size = batch_size
        self._model = TextEmbedding(model_name=model_name, cache_dir=cache_dir)
        self.dim = len(next(iter(self._model.query_embed("dimension probe"))))

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        return [v.tolist() for v in self._model.passage_embed(texts, batch_size=self._batch_size)]

    def embed_query(self, text: str) -> list[float]:
        return next(iter(self._model.query_embed(text))).tolist()


@lru_cache(maxsize=1)
def get_embedder() -> Embedder:
    embedder = FastEmbedEmbedder(settings.embedding_model, cache_dir=settings.model_cache_dir)
    if embedder.dim != EMBEDDING_DIM:
        raise RuntimeError(
            f"{embedder.model_name} produces {embedder.dim}-dim vectors but the chunks table "
            f"stores {EMBEDDING_DIM}; change the model or migrate the column"
        )
    return embedder
