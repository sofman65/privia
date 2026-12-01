from datetime import datetime

from pydantic import BaseModel, ConfigDict


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    title: str
    doc_type: str
    company: str | None = None
    period: str | None = None
    source_url: str | None = None
    filename: str
    source_format: str
    size_bytes: int
    status: str
    attempts: int
    last_error: str | None = None
    error_stage: str | None = None
    next_attempt_at: datetime | None = None
    page_count: int | None = None
    chunk_count: int | None = None
    parser_version: str | None = None
    chunker_version: str | None = None
    embedding_model: str | None = None
    created_at: datetime
    processed_at: datetime | None = None


class ChunkOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    ordinal: int
    kind: str
    locator: str | None = None
    section_path: str
    page_start: int | None = None
    page_end: int | None = None
    content: str
