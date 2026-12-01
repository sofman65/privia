"""Stub engine used when no real LLM pipeline is configured."""

from __future__ import annotations

from typing import AsyncIterator

from app.engine.base import ChatEngine
from app.engine.context import ChatContext
from app.engine.events import EngineEvent, FinalEvent, TokenEvent
from app.engine.response import ChatResponse

_STUB_REPLY = (
    "The LLM pipeline is not enabled in this deployment. "
    "Connect an inference backend and swap StubChatEngine for a real implementation."
)


class StubChatEngine(ChatEngine):
    """
    Returns a fixed message explaining that no model is wired up.

    This communicates *system readiness*, not a fake answer.
    """

    async def stream(self, query: str, context: ChatContext) -> AsyncIterator[EngineEvent]:
        words = _STUB_REPLY.split(" ")
        for i, word in enumerate(words):
            yield TokenEvent(word if i == len(words) - 1 else word + " ")
        yield FinalEvent(
            ChatResponse(content=_STUB_REPLY, sources=[], mode="stub", confidence=0.0, model="stub")
        )
