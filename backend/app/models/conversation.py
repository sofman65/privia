import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base, utcnow


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(200))
    # "empty" = no user messages yet, "active" = has user messages
    status: Mapped[str] = mapped_column(String(16), default="empty", server_default="empty")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    __table_args__ = (
        # At most one *empty* conversation per user, enforced by the database.
        # Without the WHERE clause this would be a plain unique index on
        # user_id, i.e. one conversation per user, ever.
        Index(
            "ix_conversations_one_empty_per_user",
            "user_id",
            unique=True,
            postgresql_where=text("status = 'empty'"),
        ),
        Index("ix_conversations_user_updated", "user_id", "updated_at"),
    )

    messages = relationship(
        "Message",
        back_populates="conversation",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="Message.created_at",
    )
