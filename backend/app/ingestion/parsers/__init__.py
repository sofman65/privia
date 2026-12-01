"""Route a document to the right parser by its content."""

from __future__ import annotations

from app.ingestion.errors import IngestionError
from app.ingestion.parsed import ParsedDocument
from app.ingestion.parsers import eurlex, pdf

SOURCE_FORMATS = ("eurlex_xhtml", "pdf")


def detect_format(data: bytes) -> str | None:
    """Return the source format, or None if unsupported. Cheap: safe in the API."""
    if data[:5] == b"%PDF-":
        return "pdf"
    if eurlex.looks_like_eurlex(data):
        return "eurlex_xhtml"
    return None


def current_parser_version(source_format: str) -> str:
    return eurlex.PARSER_VERSION if source_format == "eurlex_xhtml" else pdf.parser_version()


def parse(data: bytes, source_format: str) -> ParsedDocument:
    if source_format == "eurlex_xhtml":
        return eurlex.parse(data)
    if source_format == "pdf":
        return pdf.parse(data)
    raise IngestionError(f"Unsupported source format: {source_format}", stage="parse", permanent=True)
