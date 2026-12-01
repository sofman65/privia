"""
Requeue documents whose chunks are out of date.

    python -m app.cli.reindex            # chunker version or embedding model changed
    python -m app.cli.reindex --all      # every ready or failed document

Requeued documents go back to ``pending``; a running worker rebuilds their
chunks from the stored parse (no re-parsing unless the parser version changed).
"""

from __future__ import annotations

import argparse
import asyncio

from sqlalchemy import or_, update

from app.core.config import settings
from app.core.database import SessionLocal, engine
from app.ingestion.chunking import CHUNKER_VERSION
from app.models.document import Document, DocumentStatus


async def reindex(everything: bool) -> int:
    stmt = update(Document).where(Document.status.in_([DocumentStatus.READY, DocumentStatus.FAILED]))
    if not everything:
        stmt = stmt.where(
            or_(
                Document.chunker_version.is_distinct_from(CHUNKER_VERSION),
                Document.embedding_model.is_distinct_from(settings.embedding_model),
            )
        )
    stmt = stmt.values(
        status=DocumentStatus.PENDING, attempts=0, next_attempt_at=None, last_error=None, error_stage=None
    ).returning(Document.title)
    async with SessionLocal() as db:
        titles = (await db.execute(stmt)).scalars().all()
        await db.commit()
    await engine.dispose()
    for title in titles:
        print(f"requeued  {title}")
    print(f"{len(titles)} document(s) requeued (chunker {CHUNKER_VERSION}, model {settings.embedding_model})")
    return len(titles)


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.cli.reindex")
    parser.add_argument("--all", action="store_true", help="requeue every ready or failed document")
    asyncio.run(reindex(parser.parse_args().all))


if __name__ == "__main__":
    main()
