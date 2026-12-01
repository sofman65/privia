"""
Digital PDFs (annual reports, policies) via Docling.

Docling gives reading order, element types and accurate table structure,
but every heading comes back at the same level. The heading hierarchy comes
from the PDF's bookmarks instead (read with pypdfium2): each bookmark opens a
section, placed at the Docling heading that matches its title, or at the top
of its page when no heading matches.

Docling is imported lazily: only the ingestion worker needs it.
"""

from __future__ import annotations

import io
import logging
import re
from dataclasses import dataclass
from functools import lru_cache
from importlib.metadata import PackageNotFoundError, version

from app.core.config import settings
from app.ingestion.errors import IngestionError
from app.ingestion.parsed import Element, ParsedDocument, Section

logger = logging.getLogger("app.ingestion.pdf")

PARSER = "docling_pdf"
MAX_PAGES = 1500
# Below this the PDF is almost certainly scanned images, which need OCR.
MIN_CHARS_PER_PAGE = 40
# Docling labels that are layout noise, not content.
_SKIP_LABELS = {"page_header", "page_footer", "document_index", "picture", "chart", "marker"}


def parser_version() -> str:
    try:
        docling = version("docling")
    except PackageNotFoundError:
        docling = "missing"
    return f"docling_pdf/1+docling-{docling}"


@dataclass(frozen=True, slots=True)
class Bookmark:
    level: int  # 0 = top level
    title: str
    page: int  # 1-based


@dataclass(frozen=True, slots=True)
class DocItem:
    kind: str  # heading | text | list_item | table
    text: str
    page: int
    caption: str | None = None


# ---------------------------------------------------------------------------
# Section assembly (pure; unit-tested without Docling)
# ---------------------------------------------------------------------------


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _matches(heading: str, title: str) -> bool:
    a, b = _norm(heading), _norm(title)
    return bool(a and b) and (a == b or (len(b) >= 8 and (a.startswith(b) or b.startswith(a))))


def assemble_sections(items: list[DocItem], bookmarks: list[Bookmark]) -> list[Section]:
    """
    Split ``items`` (reading order) into sections opened by ``bookmarks``.

    Each bookmark's start is the first matching heading on its page (or the
    next page, since bookmarks often point one page early), else the first
    item on its page. Without bookmarks, every heading opens a flat section.
    """
    if not bookmarks:
        return _flat_sections(items)

    # Heading path for every bookmark, from levels.
    paths: list[list[str]] = []
    stack: list[str] = []
    for bm in bookmarks:
        stack = stack[: bm.level] + [bm.title]
        paths.append(list(stack))

    first_on_page: dict[int, int] = {}
    for i, item in enumerate(items):
        first_on_page.setdefault(item.page, i)

    starts: list[int | None] = []
    consumed: set[int] = set()
    floor = 0
    for bm in bookmarks:
        start = None
        for i in range(floor, len(items)):
            item = items[i]
            if item.page > bm.page + 1:
                break
            if item.page >= bm.page and item.kind == "heading" and i not in consumed and _matches(item.text, bm.title):
                start = i
                consumed.add(i)
                break
        if start is None:
            start = next((first_on_page[p] for p in sorted(first_on_page) if p >= bm.page), None)
        if start is not None:
            start = max(start, floor)
            floor = start
        starts.append(start)

    sections: list[Section] = []
    front = Section(kind="section", path=[], title=None)
    sections.append(front)
    boundaries = sorted(
        ((s, i) for i, s in enumerate(starts) if s is not None), key=lambda x: (x[0], x[1])
    )
    current = front
    b = 0
    for idx, item in enumerate(items):
        while b < len(boundaries) and boundaries[b][0] <= idx:
            bm_index = boundaries[b][1]
            current = Section(kind="section", path=paths[bm_index][:-1], title=bookmarks[bm_index].title)
            sections.append(current)
            b += 1
        if idx in consumed:
            continue  # the heading is the section title
        current.elements.append(_element(item))
    return [s for s in sections if s.elements]


def _flat_sections(items: list[DocItem]) -> list[Section]:
    sections = [Section(kind="section", path=[], title=None)]
    for item in items:
        if item.kind == "heading":
            sections.append(Section(kind="section", path=[], title=item.text))
            continue
        sections[-1].elements.append(_element(item))
    return [s for s in sections if s.elements]


def _element(item: DocItem) -> Element:
    return Element(kind=item.kind, text=item.text, page=item.page, caption=item.caption)


# ---------------------------------------------------------------------------
# PDF access
# ---------------------------------------------------------------------------


def read_outline(data: bytes) -> tuple[int, list[Bookmark], str | None]:
    """Validate the PDF and return (page_count, bookmarks, metadata title)."""
    import pypdfium2 as pdfium

    try:
        pdf = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as exc:
        # Covers corrupt files and password-protected ones.
        raise IngestionError(f"Not a readable PDF: {exc}", stage="parse", permanent=True) from exc
    try:
        pages = len(pdf)
        if pages == 0:
            raise IngestionError("PDF has no pages", stage="parse", permanent=True)
        if pages > MAX_PAGES:
            raise IngestionError(f"PDF has {pages} pages (limit {MAX_PAGES})", stage="parse", permanent=True)
        bookmarks = []
        for bm in pdf.get_toc():
            dest = bm.get_dest()
            index = dest.get_index() if dest is not None else None
            title = (bm.get_title() or "").strip()
            if index is not None and title:
                bookmarks.append(Bookmark(level=bm.level, title=title, page=index + 1))
        title = (pdf.get_metadata_dict().get("Title") or "").strip() or None
        return pages, bookmarks, title
    finally:
        pdf.close()


@lru_cache(maxsize=1)
def _converter():
    """Docling converter; loading its models is slow, so build it once per process."""
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption

    options = PdfPipelineOptions(
        do_ocr=False,  # digital PDFs only for now
        do_table_structure=True,
        artifacts_path=settings.docling_artifacts_path or None,
    )
    return DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)})


def _docling_items(data: bytes) -> list[DocItem]:
    from docling.datamodel.base_models import ConversionStatus, DocumentStream
    from docling_core.types.doc import TableItem

    result = _converter().convert(DocumentStream(name="document.pdf", stream=io.BytesIO(data)), raises_on_error=False)
    if result.status not in (ConversionStatus.SUCCESS, ConversionStatus.PARTIAL_SUCCESS):
        errors = "; ".join(str(e.error_message) for e in (result.errors or [])) or str(result.status)
        raise IngestionError(f"Docling could not convert the PDF: {errors}", stage="parse", permanent=True)

    doc = result.document
    items: list[DocItem] = []
    for item, _level in doc.iterate_items():
        label = str(getattr(item, "label", "")).split(".")[-1].lower()
        if label in _SKIP_LABELS or not getattr(item, "prov", None):
            continue
        page = item.prov[0].page_no
        if isinstance(item, TableItem):
            markdown = item.export_to_markdown(doc=doc).strip()
            if markdown:
                caption = item.caption_text(doc) or None
                items.append(DocItem(kind="table", text=markdown, page=page, caption=caption))
            continue
        text = (getattr(item, "text", "") or "").strip()
        if not text:
            continue
        if label in ("section_header", "title"):
            items.append(DocItem(kind="heading", text=text, page=page))
        elif label == "list_item":
            items.append(DocItem(kind="list_item", text=f"- {text}", page=page))
        elif label == "caption":
            continue  # attached to its table above
        else:
            items.append(DocItem(kind="text", text=text, page=page))
    return items


def parse(data: bytes) -> ParsedDocument:
    page_count, bookmarks, title = read_outline(data)
    items = _docling_items(data)
    parsed = ParsedDocument(
        parser=PARSER,
        parser_version=parser_version(),
        title=title,
        page_count=page_count,
        sections=assemble_sections(items, bookmarks),
    )
    if parsed.text_chars < MIN_CHARS_PER_PAGE * page_count:
        raise IngestionError(
            "PDF has little or no extractable text (scanned images need OCR)", stage="parse", permanent=True
        )
    logger.info("parsed PDF: %d pages, %d bookmarks, %d sections", page_count, len(bookmarks), len(parsed.sections))
    return parsed
