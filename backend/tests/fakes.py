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
