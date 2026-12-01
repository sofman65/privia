from datetime import datetime

from pydantic import BaseModel

from app.schemas.source import SourceOut


class MessageOut(BaseModel):
    role: str
    content: str
    timestamp: datetime
    mode: str | None = None
    sources: list[SourceOut] = []
    confidence: float | None = None


class ConversationOut(BaseModel):
    id: str
    title: str
    status: str = "empty"
    messages: list[MessageOut]
    created_at: datetime
    updated_at: datetime


class ConversationListItem(BaseModel):
    """Lightweight representation for the sidebar / list view."""

    id: str
    title: str
    created_at: datetime
    updated_at: datetime
    message_count: int = 0


class ConversationCreate(BaseModel):
    """Optional body when creating a new conversation."""

    title: str | None = None


class ConversationUpdate(BaseModel):
    """Fields the client may PATCH on a conversation."""

    title: str | None = None
