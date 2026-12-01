from pydantic import BaseModel, Field

from app.schemas.source import SourceOut


class QueryRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    conversation_id: str | None = None


class QueryResponse(BaseModel):
    answer: str
    mode: str
    conversation_id: str
    sources: list[SourceOut] = []
    confidence: float = 0.0
