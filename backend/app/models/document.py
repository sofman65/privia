"""Documents, their raw bytes, their stored parse, and their retrievable chunks."""

import uuid
from datetime import datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base, utcnow

# Fixed by the column type below; changing the embedding model's dimension
# needs a migration and a re-embed of every chunk.
EMBEDDING_DIM = 384


class DocumentStatus:
    PENDING = "pending"  # waiting for a worker (new, or retry scheduled)
    PROCESSING = "processing"  # claimed by a worker holding a lease
    READY = "ready"  # chunks stored and searchable
    FAILED = "failed"  # permanent error, or retries exhausted

    ALL = (PENDING, PROCESSING, READY, FAILED)


class DocumentType:
    REGULATION = "regulation"
    ANNUAL_REPORT = "annual_report"
    OTHER = "other"

    ALL = (REGULATION, ANNUAL_REPORT, OTHER)


class Document(Base):
    """
    One uploaded file within an organization, plus its ingestion state.

    The row doubles as the job record: a worker claims it with
    ``FOR UPDATE SKIP LOCKED``, holds a lease (``locked_at``/``locked_by``),
    and either marks it ready, schedules a retry, or marks it failed with
    the error and the stage that produced it.
    """

    __tablename__ = "documents"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    uploaded_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    # --- What it is ------------------------------------------------------
    title: Mapped[str] = mapped_column(String(500))
    doc_type: Mapped[str] = mapped_column(String(32), default=DocumentType.OTHER)
    company: Mapped[str | None] = mapped_column(String(200))
    period: Mapped[str | None] = mapped_column(String(50))  # e.g. "FY2025"
    source_url: Mapped[str | None] = mapped_column(Text)

    # --- The file --------------------------------------------------------
    filename: Mapped[str] = mapped_column(String(500))
    content_type: Mapped[str] = mapped_column(String(100))
    source_format: Mapped[str] = mapped_column(String(32))  # pdf | eurlex_xhtml
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    # sha256 of the raw bytes: the same file uploaded twice in one org is one document.
    content_hash: Mapped[str] = mapped_column(String(64))

    # --- Ingestion job ---------------------------------------------------
    status: Mapped[str] = mapped_column(String(16), default=DocumentStatus.PENDING)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    locked_by: Mapped[str | None] = mapped_column(String(100))
    last_error: Mapped[str | None] = mapped_column(Text)
    error_stage: Mapped[str | None] = mapped_column(String(32))  # parse | chunk | embed | store

    # --- Result ----------------------------------------------------------
    page_count: Mapped[int | None] = mapped_column(Integer)
    chunk_count: Mapped[int | None] = mapped_column(Integer)
    parser_version: Mapped[str | None] = mapped_column(String(100))
    chunker_version: Mapped[str | None] = mapped_column(String(32))
    embedding_model: Mapped[str | None] = mapped_column(String(200))

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("organization_id", "content_hash", name="uq_documents_org_hash"),
        Index("ix_documents_org_created", "organization_id", "created_at"),
        # The worker's claim query only looks at unfinished documents.
        Index(
            "ix_documents_claimable",
            "status",
            "next_attempt_at",
            postgresql_where=text("status IN ('pending', 'processing')"),
        ),
    )

    file = relationship("DocumentFile", uselist=False, cascade="all, delete-orphan", passive_deletes=True)


class DocumentFile(Base):
    """
    Raw upload bytes, kept apart from ``documents`` so listing documents
    never loads file contents. Postgres keeps everything in one store and
    lets API and worker containers share files with no volume; object
    storage (S3) is the swap once files outgrow that.
    """

    __tablename__ = "document_files"

    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True)
    data: Mapped[bytes] = mapped_column(LargeBinary)


class DocumentParse(Base):
    """
    The parser's output (``app.ingestion.parsed.ParsedDocument`` as JSON).

    Parsing is the slow step; keeping its result per parser version means
    re-chunking or re-embedding never parses the same file again.
    """

    __tablename__ = "document_parses"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    parser_version: Mapped[str] = mapped_column(String(100))
    content: Mapped[dict[str, Any]] = mapped_column(JSONB)
    seconds: Mapped[float | None] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (UniqueConstraint("document_id", "parser_version", name="uq_parses_document_version"),)


class Chunk(Base):
    """A retrievable passage with its position in the document's structure."""

    __tablename__ = "chunks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    # Denormalized from the document so retrieval filters tenants without a join.
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    ordinal: Mapped[int] = mapped_column(Integer)

    kind: Mapped[str] = mapped_column(String(16))  # article | recital | preamble | annex | text | table
    content: Mapped[str] = mapped_column(Text)
    # Breadcrumb of enclosing headings, e.g. "Chapter III … > Article 19 Reporting of …".
    section_path: Mapped[str] = mapped_column(Text, default="")
    # Citation-ready location, e.g. "Article 19(1)–(3)" or "Risk management, pp. 152–153".
    locator: Mapped[str | None] = mapped_column(String(300))
    page_start: Mapped[int | None] = mapped_column(Integer)  # None for sources without pages
    page_end: Mapped[int | None] = mapped_column(Integer)

    # How this chunk was produced; lets a re-index run per version and the
    # evaluation compare versions.
    parser_version: Mapped[str] = mapped_column(String(100))
    chunker_version: Mapped[str] = mapped_column(String(32))
    embedding_model: Mapped[str] = mapped_column(String(200))

    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIM))
    # Full-text side of hybrid search (Milestone 2). Headings are included so a
    # query like "Article 19" matches lexically.
    tsv = mapped_column(
        TSVECTOR,
        Computed("to_tsvector('english', section_path || ' ' || content)", persisted=True),
    )

    __table_args__ = (
        UniqueConstraint("document_id", "ordinal", name="uq_chunks_document_ordinal"),
        Index("ix_chunks_organization", "organization_id"),
        Index("ix_chunks_tsv", "tsv", postgresql_using="gin"),
        Index(
            "ix_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )
