"""Structured output of every ChatEngine implementation."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class Source:
    """
    One citation backing an answer.

    ``document_id`` + ``page``/``section`` locate the evidence; ``snippet`` is
    the exact retrieved text shown to the user; ``score`` is the retrieval
    (or rerank) score that produced it.
    """

    document_id: str
    title: str
    chunk_id: str | None = None
    page: int | None = None
    section: str | None = None
    snippet: str = ""
    score: float | None = None
    url: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class ChatResponse:
    """
    The contract between the engine and the API layer.

    The API layer serialises this into REST / SSE / WebSocket payloads and
    persists it on the assistant message.
    """

    content: str
    sources: list[Source] = field(default_factory=list)
    mode: str = "chat"  # "chat" | "rag" | "refusal" | "stub"
    # Retrieval confidence in [0, 1]. A RAG engine refuses below a threshold.
    confidence: float = 0.0
    model: str | None = None
