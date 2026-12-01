"""Parsers and chunker, without the database."""

import pytest

from app.ingestion.chunking import (
    MAX_TABLE_CHARS,
    chunk_document,
    embedding_text,
)
from app.ingestion.errors import IngestionError
from app.ingestion.parsed import Element, ParsedDocument, Section
from app.ingestion.parsers import detect_format, eurlex
from app.ingestion.parsers.pdf import Bookmark, DocItem, assemble_sections
from tests.conftest import fixture_bytes

# ---------------------------------------------------------------------------
# EU legislation (XHTML)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def mini():
    return eurlex.parse(fixture_bytes("mini_regulation.xhtml"))


def _section(doc, ref):
    return next(s for s in doc.sections if s.ref == ref)


def test_detects_formats():
    assert detect_format(fixture_bytes("mini_regulation.xhtml")) == "eurlex_xhtml"
    assert detect_format(b"%PDF-1.7 ...") == "pdf"
    assert detect_format(b"<html><body>hello</body></html>") is None


def test_articles_have_titles_and_heading_paths(mini):
    a1, a3 = _section(mini, "Article 1"), _section(mini, "Article 3")
    assert a1.title == "Subject matter"
    assert a1.path == ["Chapter I General provisions"]
    assert a3.path == ["Chapter II Incident reporting", "Section 1 Major incidents"]
    assert mini.title.startswith("REGULATION (EU) 2099/1")


def test_paragraph_labels_and_list_items(mini):
    a1 = _section(mini, "Article 1")
    assert [e.label for e in a1.elements] == ["1", "2"]
    assert "(a) credit institutions;" in a1.elements[1].text.splitlines()


def test_quoted_paragraph_of_another_act_stays_text(mini):
    a2 = _section(mini, "Article 2")
    # "005.001" quotes Article 5 of the amended directive: not paragraph of Article 2.
    assert [e.label for e in a2.elements] == ["1", "2"]
    assert "Quoted paragraph from the amended directive" in a2.elements[0].text


def test_unnumbered_article_kept_whole(mini):
    a3 = _section(mini, "Article 3")
    assert len(a3.elements) == 1 and a3.elements[0].label is None
    assert "within 24 hours" in a3.elements[0].text


def test_footnotes_and_markers_dropped(mini):
    all_text = "\n".join(e.text for s in mini.sections for e in s.elements)
    assert "FOOTNOTE TEXT" not in all_text
    assert "ICT systems for critical functions" in all_text  # marker "(1)" removed mid-sentence


def test_recitals_and_annex_table(mini):
    recitals = next(s for s in mini.sections if s.kind == "recitals")
    assert [e.label for e in recitals.elements] == ["1", "2"]
    annex = _section(mini, "Annex I")
    table = annex.elements[0]
    assert table.kind == "table" and table.caption == "Classification thresholds"
    assert "| Clients affected | 10 % |" in table.text


def test_not_an_act_is_a_permanent_error():
    with pytest.raises(IngestionError) as exc:
        eurlex.parse(b'<html xmlns="http://www.w3.org/1999/xhtml"><body><p class="oj-ti-art eli-subdivision">x</p></body></html>')
    assert exc.value.permanent and exc.value.stage == "parse"


def test_entity_expansion_is_rejected():
    bomb = (
        b'<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;">]>'
        b'<html xmlns="http://www.w3.org/1999/xhtml"><body>&lol2;</body></html>'
    )
    with pytest.raises(IngestionError) as exc:
        eurlex.parse(bomb)
    assert exc.value.permanent


# ---------------------------------------------------------------------------
# Chunking
# ---------------------------------------------------------------------------


def test_legislation_chunks_cite_articles(mini):
    chunks = chunk_document(mini)
    by_locator = {c.locator: c for c in chunks}
    assert by_locator["Article 3"].section_path == (
        "Chapter II Incident reporting > Section 1 Major incidents > Article 3 Reporting of major ICT-related incidents"
    )
    assert by_locator["Recitals (1)–(2)"].kind == "recital"
    assert by_locator["Annex I"].content.startswith("Classification thresholds\n\n| Criterion |")


def test_long_article_splits_with_paragraph_ranges():
    para = lambda n: Element(kind="text", text=f"{n}. " + ("Requirement text. " * 30), label=str(n))  # ~550 chars
    doc = ParsedDocument(
        parser="test", parser_version="t/1", title=None, page_count=None,
        sections=[Section(kind="article", path=["Chapter I"], ref="Article 7", title="Scope", elements=[para(n) for n in range(1, 7)])],
    )
    locators = [c.locator for c in chunk_document(doc)]
    assert locators == ["Article 7(1)–(2)", "Article 7(3)–(4)", "Article 7(5)–(6)"]


def test_table_kept_whole_or_split_by_rows_with_header():
    small = "| A | B |\n|---|---|\n| 1 | 2 |"
    big_rows = "\n".join(f"| item {i:04d} | {i * 1000:,} |" for i in range(400))
    big = f"| Item | Amount |\n|---|---|\n{big_rows}"
    doc = ParsedDocument(
        parser="test", parser_version="t/1", title=None, page_count=10,
        sections=[Section(kind="section", path=["Financial statements"], title="Balance sheet", elements=[
            Element(kind="text", text="Intro paragraph about the balance sheet.", page=3),
            Element(kind="table", text=small, page=3, caption="Small table"),
            Element(kind="table", text=big, page=4, caption="Big table"),
        ])],
    )
    chunks = chunk_document(doc)
    tables = [c for c in chunks if c.kind == "table"]
    assert tables[0].content == "Small table\n\n" + small
    big_parts = tables[1:]
    assert len(big_parts) > 1
    for part in big_parts:
        assert part.content.startswith("Big table\n\n| Item | Amount |\n|---|---|")
        assert len(part.content) <= MAX_TABLE_CHARS + 50
    assert big_parts[0].locator == "Balance sheet, p. 4"
    assert all(c.section_path == "Financial statements > Balance sheet" for c in chunks)


def test_table_padding_is_compacted():
    padded = "| in EUR million   |   2025 |\n|-------------------|--------|\n| Total assets      | 1,054,405 |"
    doc = ParsedDocument(parser="t", parser_version="t/1", title=None, page_count=1, sections=[
        Section(kind="section", path=[], title="BS", elements=[Element(kind="table", text=padded, page=1)])])
    content = chunk_document(doc)[0].content
    assert content == "| in EUR million | 2025 |\n|---|---|\n| Total assets | 1,054,405 |"


def test_split_never_leaves_tiny_fragments():
    text = "(43)\n" + " ".join(["This sentence is long enough to matter."] * 80)
    doc = ParsedDocument(parser="t", parser_version="t/1", title=None, page_count=None, sections=[
        Section(kind="recitals", path=[], ref="Recitals", elements=[Element(kind="text", text=text, label="43")])])
    chunks = chunk_document(doc)
    assert len(chunks) > 1 and all(len(c.content) >= 200 for c in chunks)


def test_short_text_under_subheadings_is_merged_not_chunked_alone():
    # Board biographies: a sub-heading before every short line.
    elements = []
    for name in ("Ann Smith", "Bo Lee", "Cy Diaz"):
        elements += [Element(kind="heading", text=name, page=40), Element(kind="text", text="Other ancillary positions: None", page=40)]
    elements += [Element(kind="heading", text="Remuneration", page=41), Element(kind="text", text="Pay details. " * 40, page=41)]
    doc = ParsedDocument(parser="t", parser_version="t/1", title=None, page_count=50, sections=[
        Section(kind="section", path=["Corporate governance"], title="Supervisory Board", elements=elements)])
    chunks = chunk_document(doc)
    assert all(len(c.content) >= 30 for c in chunks)
    assert "Bo Lee\nOther ancillary positions: None" in chunks[0].content


def test_report_locator_cites_bookmark_section_not_subheading():
    doc = ParsedDocument(parser="t", parser_version="t/1", title=None, page_count=300, sections=[
        Section(kind="section", path=["Consolidated financial statements"], title="Consolidated statement of financial position", elements=[
            Element(kind="heading", text="As at 31 December", page=218),
            Element(kind="table", text="| in EUR million | 2025 |\n|---|---|\n| Total assets | 1,054,405 |", page=218)])])
    chunk = chunk_document(doc)[0]
    assert chunk.locator == "Consolidated statement of financial position, p. 218"
    assert chunk.section_path.endswith("Consolidated statement of financial position > As at 31 December")


def test_embedding_text_has_document_and_heading_context(mini):
    chunk = next(c for c in chunk_document(mini) if c.locator == "Article 3")
    text = embedding_text("DORA", chunk)
    assert text.startswith("DORA > Chapter II Incident reporting > Section 1 Major incidents > Article 3")
    assert text.endswith(chunk.content)


# ---------------------------------------------------------------------------
# PDF sections from bookmarks (Docling output stubbed)
# ---------------------------------------------------------------------------


def test_bookmarks_give_nested_paths_and_consume_matching_headings():
    items = [
        DocItem("text", "Cover text", 1),
        DocItem("heading", "Risk management", 5),
        DocItem("text", "Our approach to risk.", 5),
        DocItem("heading", "Credit risk", 6),
        DocItem("text", "Credit risk is the risk of loss.", 6),
        DocItem("table", "| a | b |\n|---|---|\n| 1 | 2 |", 6, caption="Exposures"),
        DocItem("heading", "Stage 2 drivers", 6),  # not a bookmark: stays as a sub-heading
        DocItem("text", "Drivers text.", 6),
        DocItem("text", "Liquidity text on its own page.", 8),
    ]
    bookmarks = [
        Bookmark(0, "Risk management", 5),
        Bookmark(1, "Credit risk", 6),
        Bookmark(1, "Funding and liquidity risk", 8),  # no matching heading: starts at its page
    ]
    sections = assemble_sections(items, bookmarks)
    titles = [(s.path, s.title) for s in sections]
    assert titles == [
        ([], None),
        ([], "Risk management"),
        (["Risk management"], "Credit risk"),
        (["Risk management"], "Funding and liquidity risk"),
    ]
    credit = sections[2]
    assert [e.kind for e in credit.elements] == ["text", "table", "heading", "text"]
    assert all(e.text != "Credit risk" for s in sections for e in s.elements)  # heading consumed
    assert sections[3].elements[0].page == 8


def test_bookmark_pointing_one_page_early_still_matches_heading():
    items = [DocItem("text", "End of previous section.", 10), DocItem("heading", "Capital management", 11), DocItem("text", "CET1 ratio.", 11)]
    sections = assemble_sections(items, [Bookmark(0, "Intro", 1), Bookmark(0, "Capital management", 10)])
    cap = next(s for s in sections if s.title == "Capital management")
    assert [e.text for e in cap.elements] == ["CET1 ratio."]


def test_without_bookmarks_headings_open_flat_sections():
    items = [DocItem("heading", "Strategy", 1), DocItem("text", "We grow.", 1), DocItem("heading", "Outlook", 2), DocItem("text", "Stable.", 2)]
    sections = assemble_sections(items, [])
    assert [(s.title, [e.text for e in s.elements]) for s in sections] == [("Strategy", ["We grow."]), ("Outlook", ["Stable."])]
