"""Events yielded by ``ChatEngine.stream``.

The stream carries its own result (``FinalEvent``) instead of the engine
storing it on ``self``. Engines are shared singletons, so per-request state
on the instance would leak between concurrent requests.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Union

from app.engine.response import ChatResponse


@dataclass(frozen=True, slots=True)
class TokenEvent:
    """An incremental piece of answer text."""

    text: str


@dataclass(frozen=True, slots=True)
class FinalEvent:
    """Always the last event: the complete, structured response."""

    response: ChatResponse


EngineEvent = Union[TokenEvent, FinalEvent]
