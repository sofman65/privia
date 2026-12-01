"""
The parser-neutral representation of a parsed document.

Parsers (EU-legislation XHTML, Docling for PDFs) produce a
``ParsedDocument``; it is stored as JSON so chunking and embedding can be
re-run without parsing again; the chunker only ever reads this format.

A document is a flat list of ``Section``s in reading order. Each section
knows its heading path and holds ``Element``s (paragraphs, list items,
tables, sub-headings) with page provenance where the source has pages.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(slots=True)
class Element:
    kind: str  # text | list_item | table | heading
    text: str  # Markdown for tables
    page: int | None = None  # 1-based; None for sources without pages (XHTML)
    label: str | None = None  # paragraph "1", recital "5" — the citation fragment
    caption: str | None = None  # tables only

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Element":
        return cls(**data)


@dataclass(slots=True)
class Section:
    kind: str  # preamble | recitals | article | annex | section
    path: list[str]  # enclosing headings, outermost first
    ref: str | None = None  # citation anchor: "Article 19", "Annex I"; None for report sections
    title: str | None = None  # "Reporting of major ICT-related incidents"
    elements: list[Element] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Section":
        data = dict(data)
        data["elements"] = [Element.from_dict(e) for e in data.get("elements", [])]
        return cls(**data)


@dataclass(slots=True)
class ParsedDocument:
    parser: str  # eurlex_xhtml | docling_pdf
    parser_version: str
    title: str | None
    page_count: int | None
    sections: list[Section] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ParsedDocument":
        data = dict(data)
        data["sections"] = [Section.from_dict(s) for s in data.get("sections", [])]
        return cls(**data)

    @property
    def text_chars(self) -> int:
        return sum(len(e.text) for s in self.sections for e in s.elements)
