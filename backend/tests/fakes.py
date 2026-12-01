"""Test doubles for the ChatEngine contract."""

from typing import AsyncIterator

from app.engine import ChatContext, ChatEngine, ChatResponse, EngineEvent, FinalEvent, Source, TokenEvent


class CitingEngine(ChatEngine):
    """
    Deterministic engine that cites a source derived from the query and
    reports how much history it was given. Tokens include newlines to
    exercise SSE framing.
    """

    async def stream(self, query: str, context: ChatContext) -> AsyncIterator[EngineEvent]:
        answer = f"Answer to: {query}\n\n- history={len(context.history)}\n- org={context.organization_id}"
        for line in answer.splitlines(keepends=True):
            yield TokenEvent(line)
        yield FinalEvent(
            ChatResponse(
                content=answer,
                mode="rag",
                confidence=0.82,
                model="fake",
                sources=[
                    Source(
                        document_id=f"doc-{query}",
                        title="DORA Regulation (EU) 2022/2554",
                        chunk_id="chunk-1",
                        page=12,
                        section="Article 19(1)",
                        snippet="Financial entities shall report major ICT-related incidents...",
                        score=0.91,
                    )
                ],
            )
        )


class FakeEmbedder:
    """
    Deterministic bag-of-words hashing embedder: no model download, and
    texts sharing words get similar vectors (enough for sanity checks).
    """

    model_name = "fake-hash-384"
    dim = 384

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        return [self._embed(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)

    def _embed(self, text: str) -> list[float]:
        import hashlib
        import math
        import re

        vec = [0.0] * self.dim
        for word in re.findall(r"[a-z0-9]+", text.lower()):
            vec[int(hashlib.md5(word.encode()).hexdigest(), 16) % self.dim] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]


class FlakyEmbedder(FakeEmbedder):
    """Fails the first ``failures`` calls with a transient error."""

    def __init__(self, failures: int) -> None:
        self.failures = failures

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        if self.failures > 0:
            self.failures -= 1
            raise ConnectionError("embedding backend unavailable")
        return super().embed_passages(texts)
