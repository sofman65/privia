"""Document registration and organization-scoped access."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.ingestion.parsers import detect_format
from app.models.document import Document, DocumentFile, DocumentStatus, DocumentType


@dataclass(slots=True)
class DocumentMetadata:
    title: str | None = None
    doc_type: str | None = None
    company: str | None = None
    period: str | None = None
    source_url: str | None = None


def _clean_filename(name: str | None) -> str:
    name = (name or "document").replace("\\", "/").split("/")[-1]
    name = re.sub(r"[^\w.\- ]+", "_", name).strip() or "document"
    return name[:200]


def _default_title(filename: str) -> str:
    stem = filename.rsplit(".", 1)[0]
    return re.sub(r"[_\-]+", " ", stem).strip() or "Untitled document"


async def register_document(
    db: AsyncSession,
    *,
    organization_id: str,
    uploaded_by: str | None,
    filename: str | None,
    content_type: str | None,
    data: bytes,
    metadata: DocumentMetadata,
) -> tuple[Document, bool]:
    """
    Store a new document (pending) or return the organization's existing one
    with the same bytes. Returns ``(document, created)``.
    """
    source_format = detect_format(data)
    if source_format is None:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Unsupported file: upload a PDF or EU legislation XHTML",
        )
    doc_type = metadata.doc_type or (DocumentType.REGULATION if source_format == "eurlex_xhtml" else DocumentType.OTHER)
    if doc_type not in DocumentType.ALL:
        raise HTTPException(status_code=422, detail=f"doc_type must be one of {', '.join(DocumentType.ALL)}")

    content_hash = hashlib.sha256(data).hexdigest()
    existing = await _by_hash(db, organization_id, content_hash)
    if existing is not None:
        return existing, False

    filename = _clean_filename(filename)
    doc = Document(
        organization_id=organization_id,
        uploaded_by=uploaded_by,
        title=(metadata.title or "").strip()[:500] or _default_title(filename),
        doc_type=doc_type,
        company=metadata.company,
        period=metadata.period,
        source_url=metadata.source_url,
        filename=filename,
        content_type=(content_type or "application/octet-stream")[:100],
        source_format=source_format,
        size_bytes=len(data),
        content_hash=content_hash,
        status=DocumentStatus.PENDING,
    )
    doc.file = DocumentFile(data=data)
    db.add(doc)
    try:
        await db.commit()
    except IntegrityError:
        # Same file uploaded concurrently: the unique (org, hash) constraint picked a winner.
        await db.rollback()
        existing = await _by_hash(db, organization_id, content_hash)
        if existing is None:
            raise
        return existing, False
    return doc, True


async def _by_hash(db: AsyncSession, organization_id: str, content_hash: str) -> Document | None:
    return (
        await db.execute(
            select(Document).where(Document.organization_id == organization_id, Document.content_hash == content_hash)
        )
    ).scalar_one_or_none()


async def get_org_document(db: AsyncSession, document_id: str, organization_id: str) -> Document:
    """The document if it belongs to the organization, else 404 (never 403)."""
    doc = await db.get(Document, document_id)
    if doc is None or doc.organization_id != organization_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
    return doc


async def retry_document(db: AsyncSession, doc: Document) -> Document:
    """Replay a failed document from the start (the stored parse is reused if valid)."""
    if doc.status != DocumentStatus.FAILED:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Document is {doc.status}, not failed")
    doc.status = DocumentStatus.PENDING
    doc.attempts = 0
    doc.next_attempt_at = None
    doc.last_error = None
    doc.error_stage = None
    await db.commit()
    return doc
