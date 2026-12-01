"""
Chat engine package.

``get_engine()`` returns the active ``ChatEngine``. Routes receive it through
FastAPI's dependency injection, so tests can override it.
"""

from __future__ import annotations

from functools import lru_cache

from app.engine.base import ChatEngine
from app.engine.context import ChatContext, HistoryMessage
from app.engine.events import EngineEvent, FinalEvent, TokenEvent
from app.engine.response import ChatResponse, Source
from app.engine.stub import StubChatEngine


@lru_cache(maxsize=1)
def get_engine() -> ChatEngine:
    """Singleton engine. Safe to share because engines are stateless per request."""
    return StubChatEngine()


__all__ = [
    "ChatContext",
    "ChatEngine",
    "ChatResponse",
    "EngineEvent",
    "FinalEvent",
    "HistoryMessage",
    "Source",
    "StubChatEngine",
    "TokenEvent",
    "get_engine",
]
