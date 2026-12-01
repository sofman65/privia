"""
EU legislation from the official XHTML (EUR-Lex / Publications Office).

The markup carries the structure explicitly, so nothing is guessed:

* ``div#art_19``                 an article (heading ``p.oj-ti-art``, title ``p.oj-sti-art``)
* ``div#019.001``                paragraph 1 of article 19
* ``div#rct_5``                  recital 5
* ``div#tis_II.cpt_1.sct_2``     Title II > Chapter 1 > Section 2 (headings in
                                 ``p.oj-ti-section-1`` / ``p.oj-ti-section-2``)
* ``div#anx_I``                  Annex I
* ``.oj-note`` / ``.oj-note-tag`` footnotes and their markers (dropped)

Articles quoted inside amending provisions are not ``art_N`` subdivisions,
so they stay part of the text of the article that quotes them.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from defusedxml.ElementTree import fromstring

from app.ingestion.errors import IngestionError
from app.ingestion.parsed import Element, ParsedDocument, Section

PARSER = "eurlex_xhtml"
PARSER_VERSION = "eurlex_xhtml/1"

_NS = "{http://www.w3.org/1999/xhtml}"
_PARAGRAPH_ID = re.compile(r"^\d{3}\.\d{3}$")
_STRUCTURE_ID = re.compile(r"^(tis|cpt|sct|prt)_[\w]+$")
_ARTICLE_ID = re.compile(r"^art_(\d+[a-z]?)$")
_RECITAL_ID = re.compile(r"^rct_(\d+)$")
_ANNEX_ID = re.compile(r"^anx_([\w]+)$")
_ROMAN = re.compile(r"^[IVXLC]+$")
_BLOCK_TAGS = {"p", "div", "tr", "li", "table", "h1", "h2", "h3", "h4"}


def looks_like_eurlex(data: bytes) -> bool:
    head = data[:2_000_000]
    return b"oj-ti-art" in head and b"eli-subdivision" in head


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------


def _tag(el: ET.Element) -> str:
    return el.tag.removeprefix(_NS)


def _classes(el: ET.Element) -> set[str]:
    return set((el.get("class") or "").split())


def _text(el: ET.Element) -> str:
    """Visible text with block elements on their own lines; footnotes dropped."""
    out: list[str] = []

    def visit(node: ET.Element) -> None:
        cls = _classes(node)
        if "oj-note" in cls or "oj-note-tag" in cls:
            if node.tail:
                out.append(node.tail)
            return
        block = _tag(node) in _BLOCK_TAGS
        if block:
            out.append("\n")
        if node.text:
            out.append(node.text)
        for child in node:
            visit(child)
        if block:
            out.append("\n")
        if node.tail and node is not el:
            out.append(node.tail)

    visit(el)
    lines = (re.sub(r"[ \t ]+", " ", line).strip() for line in "".join(out).split("\n"))
    text = "\n".join(line for line in lines if line)
    # List markers sit in their own table cell: "(a)\nthe name..." -> "(a) the name..."
    return re.sub(r"(?m)^(\([a-z]{1,3}\)|\([ivxlc]+\)|\(\d{1,3}\)|\d{1,3}\.|—|-)\n", r"\1 ", text)


def _first(el: ET.Element, cls: str) -> ET.Element | None:
    for node in el.iter():
        if cls in _classes(node):
            return node
    return None


def _first_text(el: ET.Element, cls: str) -> str | None:
    node = _first(el, cls)
    return _text(node) if node is not None else None


def _tidy_heading(label: str, name: str | None) -> str:
    """'TITLE II' + 'PAYMENT SERVICE PROVIDERS' -> 'Title II Payment service providers'."""
    words = label.split()
    if words:
        words[0] = words[0].capitalize()
        words[1:] = [w if _ROMAN.match(w) else w.lower() for w in words[1:]]
    label = " ".join(words)
    if name:
        name = name.capitalize() if name.isupper() else name
        return f"{label} {name}"
    return label


def _table_markdown(table: ET.Element) -> str:
    rows = []
    for tr in table.iter(f"{_NS}tr"):
        cells = [_text(td).replace("\n", " ").replace("|", "\\|") for td in tr if _tag(td) in ("td", "th")]
        if any(cells):
            rows.append(cells)
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    lines = ["| " + " | ".join(rows[0]) + " |", "|" + "---|" * width]
    lines += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


class _Builder:
    def __init__(self) -> None:
        self.sections: list[Section] = []
        self.recitals: Section | None = None

    def walk(self, el: ET.Element, path: list[str]) -> None:
        for child in el:
            cid = child.get("id") or ""
            last = cid.split(".")[-1]
            if "oj-note" in _classes(child):
                continue
            if _STRUCTURE_ID.match(last):
                label = _first_text(child, "oj-ti-section-1") or last
                name = _first_text(child, "oj-ti-section-2")
                self.walk(child, path + [_tidy_heading(label, name)])
            elif m := _ARTICLE_ID.match(cid):
                self.sections.append(self._article(child, m.group(1), path))
            elif m := _RECITAL_ID.match(cid):
                if self.recitals is None:
                    self.recitals = Section(kind="recitals", path=[], ref="Recitals")
                    self.sections.append(self.recitals)
                text = _text(child)
                if text:
                    self.recitals.elements.append(Element(kind="text", text=text, label=m.group(1)))
            elif m := _ANNEX_ID.match(cid):
                self.sections.append(self._annex(child, m.group(1)))
            elif cid.startswith("cit_"):
                self._preamble().elements.append(Element(kind="text", text=_text(child)))
            elif cid.startswith(("fnp_", "tit_")):
                continue  # signatures / title handled separately
            else:
                self.walk(child, path)

    def _preamble(self) -> Section:
        for s in self.sections:
            if s.kind == "preamble":
                return s
        section = Section(kind="preamble", path=[], ref="Preamble")
        self.sections.insert(0, section)
        return section

    def _article(self, el: ET.Element, number: str, path: list[str]) -> Section:
        title = _first_text(el, "oj-sti-art")
        section = Section(kind="article", path=path, ref=f"Article {number}", title=title)
        digits = int(re.match(r"\d+", number).group())

        def own_paragraph(node: ET.Element) -> bool:
            # "019.003" is paragraph 3 of Article 19. Amending articles quote other
            # acts' paragraphs with ids like "001.002"; those are text, not ours.
            pid = node.get("id") or ""
            return bool(_PARAGRAPH_ID.match(pid)) and int(pid[:3]) == digits

        def contains_own(node: ET.Element) -> bool:
            return any(own_paragraph(d) for d in node.iter())

        current: list[str] = []
        label: str | None = None

        def flush() -> None:
            text = "\n".join(t for t in current if t)
            if text:
                section.elements.append(Element(kind="text", text=text, label=label))

        def visit(node: ET.Element) -> None:
            nonlocal current, label
            for child in node:
                if _classes(child) & {"oj-ti-art", "oj-sti-art"} or (child.get("id") or "").endswith(".tit_1"):
                    continue
                if own_paragraph(child):
                    flush()
                    current = [_text(child)]
                    label = child.get("id").split(".")[1].lstrip("0") or "0"
                elif contains_own(child):
                    visit(child)
                else:
                    current.append(_text(child))

        visit(el)
        flush()
        return section

    def _annex(self, el: ET.Element, number: str) -> Section:
        heading = _first_text(el, "oj-doc-ti") or f"ANNEX {number}"
        lines = heading.split("\n")
        ref = _tidy_heading(lines[0], None)
        title = " ".join(lines[1:]) or None
        section = Section(kind="annex", path=[], ref=ref, title=title)
        caption: str | None = None
        for child in el:
            classes = _classes(child)
            text = _text(child)
            if "oj-doc-ti" in classes:
                continue
            if "oj-ti-tbl" in classes:  # title of the next table, e.g. "CORRELATION TABLE"
                caption = text.capitalize() if text.isupper() else text
                continue
            if "oj-ti-grseq-1" in classes and section.title is None and len(text) <= 150:
                section.title = text.capitalize() if text.isupper() else text
                continue
            if _tag(child) == "table" and "oj-table" in classes and len(list(child.iter(f"{_NS}tr"))) > 2:
                md = _table_markdown(child)
                if md:
                    section.elements.append(Element(kind="table", text=md, caption=caption))
                    if section.title is None:
                        section.title = caption
                    caption = None
                continue
            text = _text(child)
            if text:
                section.elements.append(Element(kind="text", text=text))
        return section


def parse(data: bytes) -> ParsedDocument:
    try:
        root = fromstring(data)
    except Exception as exc:
        raise IngestionError(f"Not valid XHTML: {exc}", stage="parse", permanent=True) from exc

    body = root.find(f"{_NS}body")
    if body is None:
        raise IngestionError("XHTML has no <body>", stage="parse", permanent=True)

    title_el = next((e for e in body.iter() if e.get("id") == "tit_1"), None)
    title = " ".join(_text(title_el).split("\n")) if title_el is not None else None

    builder = _Builder()
    builder.walk(body, [])
    if not any(s.kind == "article" for s in builder.sections):
        raise IngestionError(
            "No articles found: not an EU legal act in the expected XHTML format",
            stage="parse",
            permanent=True,
        )
    return ParsedDocument(
        parser=PARSER,
        parser_version=PARSER_VERSION,
        title=title,
        page_count=None,
        sections=builder.sections,
    )
