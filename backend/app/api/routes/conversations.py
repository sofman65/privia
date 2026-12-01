"""Conversation CRUD endpoints."""

import time
from collections import defaultdict

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.deps import get_current_user, get_db
from app.models.conversation import Conversation
from app.models.message import Message
from app.schemas.conversation import (
    ConversationCreate,
    ConversationListItem,
    ConversationOut,
    ConversationUpdate,
    MessageOut,
)
from app.services.chat import (
    find_empty_conversation,
    get_or_create_empty_conversation,
    get_owned_conversation,
)

router = APIRouter(prefix="/conversations", tags=["conversations"])

# ---------------------------------------------------------------------------
# Temporal rate limiting (in-memory, per process). Replaced in Milestone 4.
# ---------------------------------------------------------------------------
_NEW_CHAT_COOLDOWN = 3  # seconds
_last_create_ts: dict[str, float] = defaultdict(float)


def _check_rate_limit(user_id: str) -> None:
    """Raise 429 if the user created a conversation too recently."""
    now = time.monotonic()
    if now - _last_create_ts[user_id] < _NEW_CHAT_COOLDOWN:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many new chats. Please wait a few seconds.",
        )
    _last_create_ts[user_id] = now


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _message_out(m: Message) -> MessageOut:
    return MessageOut(
        role=m.role,
        content=m.content,
        timestamp=m.created_at,
        mode=m.mode,
        sources=m.sources or [],
        confidence=m.confidence,
    )


def _conversation_out(conv: Conversation, messages: list[Message]) -> ConversationOut:
    return ConversationOut(
        id=conv.id,
        title=conv.title,
        status=conv.status,
        messages=[_message_out(m) for m in messages],
        created_at=conv.created_at,
        updated_at=conv.updated_at,
    )


async def _load_with_messages(db: AsyncSession, conversation_id: str, user_id: str) -> Conversation:
    result = await db.execute(
        select(Conversation)
        .where(Conversation.id == conversation_id, Conversation.user_id == user_id)
        .options(selectinload(Conversation.messages))
    )
    conv = result.scalar_one_or_none()
    if conv is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")
    return conv


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.post(
    "",
    response_model=ConversationOut,
    status_code=status.HTTP_201_CREATED,
    summary="Create or return empty conversation",
)
async def create_conversation(
    payload: ConversationCreate = ConversationCreate(),
    user_id: str = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Idempotent new-chat endpoint: if the user already has an empty
    conversation, return it; otherwise rate-limit and create one.
    """
    existing = await find_empty_conversation(db, user_id)
    if existing is not None:
        return _conversation_out(existing, [])

    _check_rate_limit(user_id)
    conv, _ = await get_or_create_empty_conversation(db, user_id, payload.title)
    return _conversation_out(conv, [])


@router.get("", response_model=list[ConversationListItem], summary="List conversations")
async def list_conversations(
    user_id: str = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    message_count = (
        select(func.count(Message.id))
        .where(Message.conversation_id == Conversation.id)
        .correlate(Conversation)
        .scalar_subquery()
    )
    result = await db.execute(
        select(Conversation, message_count)
        .where(Conversation.user_id == user_id)
        .order_by(Conversation.updated_at.desc())
    )
    return [
        ConversationListItem(
            id=c.id,
            title=c.title,
            created_at=c.created_at,
            updated_at=c.updated_at,
            message_count=count,
        )
        for c, count in result.all()
    ]


@router.get("/{conversation_id}", response_model=ConversationOut, summary="Get conversation with messages")
async def get_conversation(
    conversation_id: str,
    user_id: str = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    conv = await _load_with_messages(db, conversation_id, user_id)
    return _conversation_out(conv, conv.messages)


@router.patch("/{conversation_id}", response_model=ConversationOut, summary="Update conversation")
async def update_conversation(
    conversation_id: str,
    payload: ConversationUpdate,
    user_id: str = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    conv = await _load_with_messages(db, conversation_id, user_id)
    if payload.title is not None:
        conv.title = payload.title
    await db.commit()
    return _conversation_out(conv, conv.messages)


@router.delete(
    "/{conversation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Delete conversation",
)
async def delete_conversation(
    conversation_id: str,
    user_id: str = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    conv = await get_owned_conversation(db, conversation_id, user_id)
    await db.delete(conv)
    await db.commit()
