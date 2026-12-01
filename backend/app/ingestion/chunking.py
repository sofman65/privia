"""
Chunking from a ``ParsedDocument``.

* Articles: paragraphs packed into chunks of about ``TARGET_CHARS``; the
  locator names the paragraphs covered ("Article 19(1)–(3)").
* Recitals: consecutive recitals packed together ("Recitals (4)–(7)").
* Preamble / annexes / report sections: text packed under the current
  sub-heading; every table is its own chunk, kept whole with its caption
  (split by rows, header repeated, only when very large).

Every chunk carries its heading path, so the embedding and full-text index
see "Chapter III … > Article 19 Reporting of …" alongside the text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.ingestion.parsed import Element, ParsedDocument, Section

# Bump when chunk boundaries or text change, so stored chunks can be compared
# and re-built per version.
# 2: short text under a sub-heading stays with what follows (no tiny chunks);
#    report locators cite the bookmark section before the sub-heading.
CHUNKER_VERSION = "2"

TARGET_CHARS = 1200
MAX_CHARS = 1800
# Small embedding models read ~512 tokens (~2,000 characters); larger tables
# are split by rows with the header repeated.
MAX_TABLE_CHARS = 2400
MIN_PART_CHARS = 200
_SENTENCE_END = re.compile(r"(?<=[.;:])\s+(?=[A-Z(‘'\"])")


@dataclass(slots=True)
class ChunkDraft:
    kind: str  # preamble | recital | article | annex | text | table
    content: str
    section_path: str
    locator: str | None
    page_start: int | None
    page_end: int | None


@dataclass(slots=True)
class _Piece:
    label: str | None
    text: str
    page_start: int | None
    page_end: int | None


# ---------------------------------------------------------------------------
# Packing helpers
# ---------------------------------------------------------------------------


def _split_long(text: str) -> list[str]:
    """Split oversized text at sentence boundaries (hard cut as a last resort)."""
    if len(text) <= MAX_CHARS:
        return [text]
    parts: list[str] = []
    current = ""
    for sentence in re.split(r"\n|" + _SENTENCE_END.pattern, text):
        sentence = sentence.strip()
        if not sentence:
            continue
        while len(sentence) > MAX_CHARS:
            if current:
                parts.append(current)
                current = ""
            parts.append(sentence[:TARGET_CHARS])
            sentence = sentence[TARGET_CHARS:]
        if current and len(current) + 1 + len(sentence) > TARGET_CHARS:
            parts.append(current)
            current = sentence
        else:
            current = f"{current}\n{sentence}" if current else sentence
    if current:
        parts.append(current)
    # Never leave a fragment ("(43)", a lone heading line) as its own chunk.
    merged: list[str] = []
    for part in parts:
        if merged and (len(part) < MIN_PART_CHARS or len(merged[-1]) < MIN_PART_CHARS) and len(merged[-1]) + len(part) <= MAX_CHARS:
            merged[-1] = f"{merged[-1]}\n{part}"
        else:
            merged.append(part)
    return merged


def _explode(pieces: list[_Piece]) -> list[_Piece]:
    return [
        _Piece(p.label, part, p.page_start, p.page_end) for p in pieces for part in _split_long(p.text)
    ]


def _pack(pieces: list[_Piece]) -> list[list[_Piece]]:
    groups: list[list[_Piece]] = []
    current: list[_Piece] = []
    size = 0
    for piece in pieces:
        if current and size + len(piece.text) > TARGET_CHARS:
            groups.append(current)
            current, size = [], 0
        current.append(piece)
        size += len(piece.text) + 1
    if current:
        groups.append(current)
    return groups


def _range(labels: list[str]) -> str:
    unique = list(dict.fromkeys(labels))
    return f"({unique[0]})" if len(unique) == 1 else f"({unique[0]})–({unique[-1]})"


def _pages(group: list[_Piece]) -> tuple[int | None, int | None]:
    pages = [p for piece in group for p in (piece.page_start, piece.page_end) if p is not None]
    return (min(pages), max(pages)) if pages else (None, None)


def _page_suffix(start: int | None, end: int | None) -> str:
    if start is None:
        return ""
    return f"p. {start}" if start == end else f"pp. {start}–{end}"


def _compact_table(markdown: str) -> str:
    """Drop the column-alignment padding Docling adds ("|  52,889  |" -> "| 52,889 |")."""
    rows = []
    for row in markdown.splitlines():
        row = re.sub(r" {2,}", " ", row.strip())
        row = re.sub(r"-{3,}", "---", row)
        rows.append(row)
    return "\n".join(rows)


def _split_table(markdown: str) -> list[str]:
    markdown = _compact_table(markdown)
    if len(markdown) <= MAX_TABLE_CHARS:
        return [markdown]
    rows = markdown.splitlines()
    header, body = rows[:2], rows[2:]
    parts, current = [], list(header)
    for row in body:
        if len("\n".join(current + [row])) > MAX_TABLE_CHARS and len(current) > len(header):
            parts.append("\n".join(current))
            current = list(header)
        current.append(row)
    if len(current) > len(header):
        parts.append("\n".join(current))
    return parts


# ---------------------------------------------------------------------------
# Chunker
# ---------------------------------------------------------------------------


def _heading(section: Section) -> str | None:
    parts = [p for p in (section.ref, section.title) if p]
    return " ".join(parts) or None


def _path(section: Section, sub: str | None = None) -> str:
    parts = list(section.path)
    heading = _heading(section)
    if heading:
        parts.append(heading)
    if sub:
        parts.append(sub)
    return " > ".join(parts)


def chunk_document(parsed: ParsedDocument) -> list[ChunkDraft]:
    chunks: list[ChunkDraft] = []
    for section in parsed.sections:
        if section.kind == "article":
            chunks.extend(_article(section))
        elif section.kind == "recitals":
            chunks.extend(_recitals(section))
        else:
            chunks.extend(_flow(section))
    return chunks


def _article(section: Section) -> list[ChunkDraft]:
    pieces = _explode([_Piece(e.label, e.text, e.page, e.page) for e in section.elements if e.kind != "table"])
    groups = _pack(pieces)
    out = []
    for group in groups:
        labels = [p.label for p in group if p.label]
        locator = section.ref if len(groups) == 1 or not labels else f"{section.ref}{_range(labels)}"
        start, end = _pages(group)
        out.append(ChunkDraft("article", "\n".join(p.text for p in group), _path(section), locator, start, end))
    for e in section.elements:
        if e.kind == "table":
            out.extend(_table_chunks(section, e, None, section.ref))
    return out


def _recitals(section: Section) -> list[ChunkDraft]:
    pieces = _explode([_Piece(e.label, e.text, e.page, e.page) for e in section.elements])
    out = []
    for group in _pack(pieces):
        labels = [p.label for p in group if p.label]
        if not labels:
            locator = "Recitals"
        elif len(set(labels)) == 1:
            locator = f"Recital ({labels[0]})"
        else:
            locator = f"Recitals {_range(labels)}"
        start, end = _pages(group)
        out.append(ChunkDraft("recital", "\n".join(p.text for p in group), "Recitals", locator, start, end))
    return out


def _flow(section: Section) -> list[ChunkDraft]:
    """Preamble, annexes and report sections: text under sub-headings, tables apart."""
    kind = {"preamble": "preamble", "annex": "annex"}.get(section.kind, "text")
    out: list[ChunkDraft] = []
    sub: str | None = None
    pieces: list[_Piece] = []

    def flush() -> None:
        nonlocal pieces
        for group in _pack(_explode(pieces)):
            start, end = _pages(group)
            path = _path(section, sub)
            out.append(ChunkDraft(kind, "\n".join(p.text for p in group), path, _locator(section, sub, start, end), start, end))
        pieces = []

    for e in section.elements:
        if e.kind == "heading":
            if pieces and sum(len(p.text) for p in pieces) < MIN_PART_CHARS:
                # Too little under the previous sub-heading to stand alone
                # (e.g. "Other ancillary positions: None"): keep going, with
                # the new heading inline.
                pieces.append(_Piece(None, e.text, e.page, e.page))
                continue
            flush()
            sub = e.text
        elif e.kind == "table":
            flush()
            out.extend(_table_chunks(section, e, sub, None))
        else:
            pieces.append(_Piece(None, e.text, e.page, e.page))
    flush()
    return out


def _locator(section: Section, sub: str | None, start: int | None, end: int | None) -> str | None:
    # Cite the section a reader can find in the table of contents (the
    # bookmark), not a local sub-heading such as "As at 31 December".
    anchor = section.ref or section.title or sub
    pages = _page_suffix(start, end)
    if anchor and pages:
        return f"{anchor[:150]}, {pages}"
    return anchor[:150] if anchor else (pages or None)


def _table_chunks(section: Section, table: Element, sub: str | None, ref: str | None) -> list[ChunkDraft]:
    out = []
    for part in _split_table(table.text):
        content = f"{table.caption}\n\n{part}" if table.caption else part
        locator = _locator(section, sub, table.page, table.page) if ref is None else ref
        out.append(ChunkDraft("table", content, _path(section, sub), locator, table.page, table.page))
    return out


def embedding_text(document_title: str, chunk: ChunkDraft) -> str:
    """What gets embedded: document and heading context, then the passage."""
    header = " > ".join(p for p in (document_title, chunk.section_path) if p)
    return f"{header}\n\n{chunk.content}" if header else chunk.content
