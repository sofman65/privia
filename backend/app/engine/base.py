"""Abstract base class for all chat engine implementations."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import AsyncIterator

from app.engine.context import ChatContext
from app.engine.events import EngineEvent, FinalEvent
from app.engine.response import ChatResponse


class ChatEngine(ABC):
    """
    Boundary between the API layer and whatever generates answers.

    Implementations must be **stateless per request**: one instance serves
    all concurrent requests, so everything about a request lives in the
    arguments and in the events the stream yields.
    """

    @abstractmethod
    def stream(self, query: str, context: ChatContext) -> AsyncIterator[EngineEvent]:
        """
        Yield zero or more ``TokenEvent`` and then exactly one ``FinalEvent``.

        Implement as an ``async def`` generator.
        """
        ...

    async def answer(self, query: str, context: ChatContext) -> ChatResponse:
        """Run the stream to completion and return the final response."""
        final: ChatResponse | None = None
        async for event in self.stream(query, context):
            if isinstance(event, FinalEvent):
                final = event.response
        if final is None:
            raise RuntimeError(f"{type(self).__name__}.stream() ended without a FinalEvent")
        return final
