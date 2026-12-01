"""
Conversation turn lifecycle, shared by the REST, SSE and WebSocket transports.

A turn is two short transactions around the engine call:

1. ``start_turn``  – resolve/create the conversation, persist the user message.
2. engine runs (no DB session held open while the model generates).
3. ``finish_turn`` – persist the assistant message with its sources.
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import HTTPException, status
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import utcnow
from app.engine import ChatContext, ChatResponse, HistoryMessage
from app.models.conversation import Conversation
from app.models.message import Message
from app.models.user import User

HISTORY_LIMIT = 20
DEFAULT_TITLE = "New conversation"


@dataclass(frozen=True, slots=True)
class Turn:
    question: str
    conversation_id: str
    context: ChatContext


# ---------------------------------------------------------------------------
# Conversations
# ---------------------------------------------------------------------------


async def get_owned_conversation(db: AsyncSession, conversation_id: str, user_id: str) -> Conversation:
    """Fetch a conversation and verify ownership, or 404 (never 403: don't leak existence)."""
    conv = await db.get(Conversation, conversation_id)
    if conv is None or conv.user_id != user_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")
    return conv


async def find_empty_conversation(db: AsyncSession, user_id: str) -> Conversation | None:
    result = await db.execute(
        select(Conversation).where(Conversation.user_id == user_id, Conversation.status == "empty")
    )
    return result.scalar_one_or_none()


async def get_or_create_empty_conversation(
    db: AsyncSession, user_id: str, title: str | None = None
) -> tuple[Conversation, bool]:
    """
    Return the user's single empty conversation, creating it if needed.

    Two concurrent requests can both see "no empty conversation" and both
    insert; the partial unique index rejects the second, which then re-reads
    the winner's row. Returns ``(conversation, created)``.
    """
    existing = await find_empty_conversation(db, user_id)
    if existing is not None:
        return existing, False

    conv = Conversation(user_id=user_id, title=title or DEFAULT_TITLE, status="empty")
    db.add(conv)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        existing = await find_empty_conversation(db, user_id)
        if existing is None:
            raise
        return existing, False
    return conv, True


# ---------------------------------------------------------------------------
# Turns
# ---------------------------------------------------------------------------


def _title_from_prompt(prompt: str) -> str:
    text = prompt.strip()
    return text[:40] + ("..." if len(text) > 40 else "")


async def _load_history(db: AsyncSession, conversation_id: str) -> list[HistoryMessage]:
    result = await db.execute(
        select(Message.role, Message.content)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.created_at.desc())
        .limit(HISTORY_LIMIT)
    )
    rows = list(result.all())
    rows.reverse()
    return [HistoryMessage(role=role, content=content) for role, content in rows]


async def start_turn(
    db: AsyncSession, user: User, conversation_id: str | None, question: str
) -> Turn:
    """Persist the user's question and build the engine context."""
    question = question.strip()
    if not question:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Question is required")

    if conversation_id:
        conv = await get_owned_conversation(db, conversation_id, user.id)
    else:
        conv, _ = await get_or_create_empty_conversation(db, user.id)

    history = await _load_history(db, conv.id)

    if conv.status == "empty":
        if not conv.title.strip() or conv.title == DEFAULT_TITLE:
            conv.title = _title_from_prompt(question)
        conv.status = "active"
    conv.updated_at = utcnow()
    db.add(Message(conversation_id=conv.id, role="user", content=question))
    await db.commit()

    return Turn(
        question=question,
        conversation_id=conv.id,
        context=ChatContext(
            user_id=user.id,
            organization_id=user.organization_id,
            conversation_id=conv.id,
            history=history,
        ),
    )


async def finish_turn(db: AsyncSession, turn: Turn, response: ChatResponse) -> None:
    """Persist the assistant's answer, including structured sources."""
    db.add(
        Message(
            conversation_id=turn.conversation_id,
            role="assistant",
            content=response.content,
            mode=response.mode,
            sources=[s.to_dict() for s in response.sources],
            confidence=response.confidence,
        )
    )
    await db.execute(
        update(Conversation)
        .where(Conversation.id == turn.conversation_id)
        .values(updated_at=utcnow())
    )
    await db.commit()


def response_payload(turn: Turn, response: ChatResponse) -> dict:
    """Metadata sent to clients when a turn completes."""
    return {
        "conversation_id": turn.conversation_id,
        "mode": response.mode,
        "confidence": response.confidence,
        "sources": [s.to_dict() for s in response.sources],
    }
