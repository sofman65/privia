# -------------------------------------------------------------------
# Privia backend – production images
#
#   docker build -t privia-api .                    # API (default target)
#   docker build --target worker -t privia-worker . # ingestion worker
#
# Both share the dependency layer and the embedding model. Only the worker
# carries Docling (PyTorch + layout/table models), keeping the API small.
# -------------------------------------------------------------------

FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    MODEL_CACHE_DIR=/app/models/fastembed

WORKDIR /app

RUN addgroup --system --gid 1000 appgroup && \
    adduser --system --uid 1000 --ingroup appgroup appuser

# -------------------------------------------------------------------
# Shared dependencies + embedding model (baked in: no download at runtime)
# -------------------------------------------------------------------
FROM base AS deps

COPY requirements.txt .
RUN pip install -r requirements.txt && \
    python -c "from fastembed import TextEmbedding; TextEmbedding('BAAI/bge-small-en-v1.5', cache_dir='/app/models/fastembed')"

# -------------------------------------------------------------------
# Ingestion worker
# -------------------------------------------------------------------
FROM deps AS worker

# Runtime libraries Docling's image/layout stack links against.
RUN apt-get update && \
    apt-get install -y --no-install-recommends libgl1 libglib2.0-0 && \
    rm -rf /var/lib/apt/lists/*

COPY requirements-worker.txt .
# CPU-only PyTorch wheels (the default Linux wheels bundle CUDA, several GB).
RUN pip install --extra-index-url https://download.pytorch.org/whl/cpu -r requirements-worker.txt && \
    docling-tools models download layout tableformer -o /app/models/docling

COPY alembic.ini .
COPY alembic/ alembic/
COPY app/ app/

USER appuser

ENV ENV=production \
    DOCLING_ARTIFACTS_PATH=/app/models/docling \
    HF_HUB_OFFLINE=1

CMD ["python", "-m", "app.worker"]

# -------------------------------------------------------------------
# API (last stage = default target)
# -------------------------------------------------------------------
FROM deps AS api

COPY alembic.ini .
COPY alembic/ alembic/
COPY app/ app/

USER appuser

EXPOSE 8000

# DATABASE_URL must be provided at runtime, e.g.
#   postgresql+asyncpg://user:pass@host:5432/privia
ENV PORT=8000 \
    ENV=production

# Run migrations then start uvicorn
CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]
