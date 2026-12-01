"""The engine is a shared singleton; concurrent requests must not see each other's results."""

import asyncio
from typing import AsyncIterator

import pytest

from app.engine import ChatContext, ChatEngine, ChatResponse, EngineEvent, FinalEvent, Source, TokenEvent


class SlowEngine(ChatEngine):
    async def stream(self, query: str, context: ChatContext) -> AsyncIterator[EngineEvent]:
        for _ in range(5):
            await asyncio.sleep(0)  # force interleaving between concurrent streams
            yield TokenEvent(query)
        yield FinalEvent(ChatResponse(content=query, sources=[Source(document_id=query, title=query)]))


@pytest.mark.asyncio
async def test_concurrent_answers_do_not_share_state():
    engine = SlowEngine()
    ctx = ChatContext(user_id="u", organization_id="o")
    a, b = await asyncio.gather(engine.answer("A", ctx), engine.answer("B", ctx))
    assert a.sources[0].document_id == "A"
    assert b.sources[0].document_id == "B"


@pytest.mark.asyncio
async def test_answer_requires_final_event():
    class Broken(ChatEngine):
        async def stream(self, query, context):
            yield TokenEvent("x")

    with pytest.raises(RuntimeError):
        await Broken().answer("q", ChatContext(user_id="u", organization_id="o"))
