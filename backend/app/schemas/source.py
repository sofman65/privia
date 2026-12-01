from pydantic import BaseModel


class SourceOut(BaseModel):
    """API shape of ``app.engine.Source``."""

    document_id: str
    title: str
    chunk_id: str | None = None
    page: int | None = None
    section: str | None = None
    snippet: str = ""
    score: float | None = None
    url: str | None = None
