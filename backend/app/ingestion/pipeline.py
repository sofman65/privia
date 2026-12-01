"""
Ingestion job: claim -> parse -> chunk -> embed -> store.

A document row is its own job record. Workers claim one with
``FOR UPDATE SKIP LOCKED`` (so any number of workers can run), hold a lease,
and finish by writing chunks, scheduling a retry, or failing the document.

Reliability rules (the EventFlow patterns, on Postgres):

* Idempotent: chunks are replaced wholesale in one transaction, so running a
  document twice never duplicates them; the same file in one organization is
  one document (content hash).
* Parse once: the parse is stored per parser version and reused on retries
  and re-indexes.
* Retries: transient errors are retried with exponential backoff up to
  ``ingestion_max_attempts``; permanent errors fail at once. Failures keep the
  error and the stage that raised it (the dead-letter record), and
  ``POST /documents/{id}/retry`` replays them.
* Leases: a worker that dies leaves its document claimable again after
  ``ingestion_lease_seconds``. Every write checks the lease is still ours.
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import time
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import delete, insert, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.core.config import settings
from app.core.database import SessionLocal, utcnow
from app.ingestion import parsers
from app.ingestion.chunking import CHUNKER_VERSION, chunk_document, embedding_text
from app.ingestion.embeddings import Embedder
from app.ingestion.errors import IngestionError
from app.ingestion.parsed import ParsedDocument
from app.models.document import Chunk, Document, DocumentFile, DocumentParse, DocumentStatus

logger = logging.getLogger("app.ingestion")

BACKOFF_BASE_SECONDS = 30
BACKOFF_MAX_SECONDS = 3600

_CLAIM_SQL = text(
    """
    UPDATE documents
       SET status = 'processing', locked_at = now(), locked_by = :worker,
           attempts = attempts + 1, updated_at = now()
     WHERE id = (
           SELECT id FROM documents
            WHERE (status = 'pending' AND (next_attempt_at IS NULL OR next_attempt_at <= now()))
               OR (status = 'processing' AND locked_at < now() - make_interval(secs => :lease))
            ORDER BY created_at
              FOR UPDATE SKIP LOCKED
            LIMIT 1)
    RETURNING id
    """
)


def default_worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


def backoff_seconds(attempt: int) -> int:
    """30 s, 2 min, 8 min, … capped at an hour."""
    return min(BACKOFF_BASE_SECONDS * 4 ** max(attempt - 1, 0), BACKOFF_MAX_SECONDS)


@dataclass(frozen=True, slots=True)
class _Job:
    id: str
    organization_id: str
    title: str
    source_format: str
    attempts: int
    data: bytes


async def claim_next(worker_id: str) -> str | None:
    async with SessionLocal() as db:
        row = (await db.execute(_CLAIM_SQL, {"worker": worker_id, "lease": settings.ingestion_lease_seconds})).first()
        await db.commit()
    return row[0] if row else None


async def _load(document_id: str) -> _Job | None:
    async with SessionLocal() as db:
        doc = await db.get(Document, document_id)
        file = await db.get(DocumentFile, document_id)
        if doc is None or file is None:
            return None
        return _Job(doc.id, doc.organization_id, doc.title, doc.source_format, doc.attempts, file.data)


async def _load_or_parse(job: _Job) -> ParsedDocument:
    version = parsers.current_parser_version(job.source_format)
    async with SessionLocal() as db:
        stored = (
            await db.execute(
                select(DocumentParse.content).where(
                    DocumentParse.document_id == job.id, DocumentParse.parser_version == version
                )
            )
        ).scalar_one_or_none()
    if stored is not None:
        logger.info("document %s: reusing stored parse (%s)", job.id, version)
        return ParsedDocument.from_dict(stored)

    started = time.perf_counter()
    parsed = await asyncio.to_thread(parsers.parse, job.data, job.source_format)
    seconds = time.perf_counter() - started
    async with SessionLocal() as db:
        await db.execute(
            pg_insert(DocumentParse)
            .values(document_id=job.id, parser_version=parsed.parser_version, content=parsed.to_dict(), seconds=seconds)
            .on_conflict_do_nothing(constraint="uq_parses_document_version")
        )
        await db.commit()
    logger.info("document %s: parsed in %.1fs (%s)", job.id, seconds, parsed.parser_version)
    return parsed


async def _owned(db, document_id: str, worker_id: str) -> Document | None:
    """The document, locked, only if this worker still holds its lease."""
    return (
        await db.execute(
            select(Document)
            .where(
                Document.id == document_id,
                Document.status == DocumentStatus.PROCESSING,
                Document.locked_by == worker_id,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()


async def _store(job: _Job, worker_id: str, parsed: ParsedDocument, drafts, vectors, embedder: Embedder) -> bool:
    rows = [
        {
            "document_id": job.id,
            "organization_id": job.organization_id,
            "ordinal": i,
            "kind": d.kind,
            "content": d.content,
            "section_path": d.section_path,
            "locator": d.locator,
            "page_start": d.page_start,
            "page_end": d.page_end,
            "parser_version": parsed.parser_version,
            "chunker_version": CHUNKER_VERSION,
            "embedding_model": embedder.model_name,
            "embedding": vector,
        }
        for i, (d, vector) in enumerate(zip(drafts, vectors, strict=True))
    ]
    async with SessionLocal() as db:
        doc = await _owned(db, job.id, worker_id)
        if doc is None:
            logger.warning("document %s: lease lost or document deleted; discarding results", job.id)
            return False
        await db.execute(delete(Chunk).where(Chunk.document_id == job.id))
        await db.execute(insert(Chunk), rows)
        doc.status = DocumentStatus.READY
        doc.chunk_count = len(rows)
        doc.page_count = parsed.page_count
        doc.parser_version = parsed.parser_version
        doc.chunker_version = CHUNKER_VERSION
        doc.embedding_model = embedder.model_name
        doc.processed_at = utcnow()
        doc.locked_at = doc.locked_by = doc.next_attempt_at = None
        doc.last_error = doc.error_stage = None
        await db.commit()
    return True


async def _record_failure(document_id: str, worker_id: str, stage: str, message: str, permanent: bool) -> str | None:
    async with SessionLocal() as db:
        doc = await _owned(db, document_id, worker_id)
        if doc is None:
            return None
        doc.last_error = message[:4000]
        doc.error_stage = stage
        doc.locked_at = doc.locked_by = None
        if permanent or doc.attempts >= settings.ingestion_max_attempts:
            doc.status = DocumentStatus.FAILED
            doc.next_attempt_at = None
        else:
            doc.status = DocumentStatus.PENDING
            doc.next_attempt_at = utcnow() + timedelta(seconds=backoff_seconds(doc.attempts))
        await db.commit()
        return doc.status


async def process(document_id: str, worker_id: str, embedder: Embedder) -> str | None:
    """Run one claimed document to ready / retry / failed. Returns the new status."""
    job = await _load(document_id)
    if job is None:
        return None
    if job.attempts > settings.ingestion_max_attempts:
        # Only reachable when earlier workers died holding the lease.
        return await _record_failure(
            job.id, worker_id, "parse", "Gave up: workers repeatedly lost the lease on this document", True
        )

    stage = "parse"
    try:
        parsed = await _load_or_parse(job)
        stage = "chunk"
        drafts = chunk_document(parsed)
        if not drafts:
            raise IngestionError("Document produced no text to index", stage="chunk", permanent=True)
        stage = "embed"
        texts = [embedding_text(job.title, d) for d in drafts]
        vectors = await asyncio.to_thread(embedder.embed_passages, texts)
        stage = "store"
        stored = await _store(job, worker_id, parsed, drafts, vectors, embedder)
        if stored:
            logger.info("document %s: ready, %d chunks", job.id, len(drafts))
            return DocumentStatus.READY
        return None
    except IngestionError as exc:
        logger.warning("document %s: %s error at %s: %s", job.id, "permanent" if exc.permanent else "transient", exc.stage, exc)
        return await _record_failure(job.id, worker_id, exc.stage, str(exc), exc.permanent)
    except Exception as exc:  # unknown errors are retried
        logger.exception("document %s: unexpected error at %s", job.id, stage)
        return await _record_failure(job.id, worker_id, stage, f"{type(exc).__name__}: {exc}", False)


async def run_once(worker_id: str, embedder: Embedder) -> str | None:
    """Claim and process one document. Returns its id, or None if the queue is empty."""
    document_id = await claim_next(worker_id)
    if document_id is None:
        return None
    await process(document_id, worker_id, embedder)
    return document_id
