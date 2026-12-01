"""Async database engine and session factory (PostgreSQL + asyncpg).

One Postgres instance holds both relational app data and, via pgvector,
document embeddings. Schema is owned by Alembic — the app never calls
``create_all``.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.core.config import settings

# pgvector's SQLAlchemy `Vector` type converts list[float] to and from the
# vector text format itself; registering pgvector's asyncpg codec as well
# makes the two conversions collide.
engine = create_async_engine(settings.database_url, pool_pre_ping=True)

# expire_on_commit=False: ORM objects stay readable after commit, which async
# code needs because attribute refresh would otherwise require an await.
SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


def utcnow() -> datetime:
    """Timezone-aware UTC now (``datetime.utcnow`` is deprecated and naive)."""
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass
