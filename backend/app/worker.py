"""
Ingestion worker.

    python -m app.worker

Claims pending documents one at a time and runs them through the pipeline.
Run as many as you like: claims use ``FOR UPDATE SKIP LOCKED``. On SIGTERM /
SIGINT the worker finishes its current document and exits.
"""

from __future__ import annotations

import asyncio
import logging
import signal

from app.core.config import settings
from app.core.database import engine
from app.core.logging import setup_logging
from app.ingestion.embeddings import get_embedder
from app.ingestion.pipeline import default_worker_id, run_once

logger = logging.getLogger("app.worker")


async def main() -> None:
    setup_logging(settings.env)
    worker_id = default_worker_id()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    # Load the embedding model before taking work, so a bad model or cache
    # fails the worker at startup rather than every document.
    embedder = await asyncio.to_thread(get_embedder)
    logger.info("worker %s ready (embedding model %s)", worker_id, embedder.model_name)

    try:
        while not stop.is_set():
            try:
                document_id = await run_once(worker_id, embedder)
            except Exception:
                # Database unreachable etc.: back off instead of spinning.
                logger.exception("worker loop error")
                document_id = None
                await asyncio.sleep(5)
            if document_id is None:
                try:
                    await asyncio.wait_for(stop.wait(), timeout=settings.ingestion_poll_seconds)
                except TimeoutError:
                    pass
    finally:
        await engine.dispose()
        logger.info("worker %s stopped", worker_id)


if __name__ == "__main__":
    asyncio.run(main())
