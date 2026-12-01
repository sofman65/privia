# ADR 0001: How documents are parsed for ingestion

- Status: accepted
- Date: 2026-12-01
- Context: Milestone 1 (ingestion)

## Decision

Parse once into a structured representation, store it, and chunk from it. Route by source type:

| Source | Parser | Structure comes from |
|---|---|---|
| EU legislation (PSD2, DORA, …) | Official XHTML from the EU Publications Office, standard-library XML parser | The markup itself: `art_N`, paragraph ids `NNN.NNN`, recitals `rct_N`, hierarchy in ids (`tis_II.cpt_1.sct_1`) |
| Digital PDFs (annual reports, policies) | Docling (layout + table-structure models, OCR off) | Docling elements and tables; heading hierarchy from the PDF's bookmarks |
| Scanned PDFs | Not supported yet (fail as a permanent error) | — |

The parsed result is stored as JSON together with the parser name and version, and Markdown is rendered from it. Every chunk records the parser version, chunker version and embedding model, so a re-index is one job and the evaluation can compare versions.

## Evidence (spike, 2026-12-01, Apple Silicon Mac, CPU)

Docling 2.155 (MIT, pulls in PyTorch; environment ≈ 1.4 GB):

| Document | Pages | Time | s/page | Peak RSS | Tables |
|---|---|---|---|---|---|
| PSD2 (Directive (EU) 2015/2366) | 93 | 48 s | 0.51 | 1.2 GB | 12 |
| DORA (Regulation (EU) 2022/2554) | 79 | 23 s | 0.29 | 1.6 GB | 1 |
| ING Group Annual Report 2025, pp. 1–30 | 30 | 21 s | 0.69 | 1.5 GB | 5 |
| ING Group Annual Report 2025, pp. 216–245 | 30 | 36 s | 1.20 | 1.4 GB | 22 |

Findings:

1. **Tables are accurate.** On ING's consolidated balance sheet, all 32 amounts match the PDF page verbatim and the asset lines sum exactly to the stated totals for both years. Plain text extraction cannot produce this table at all. Note references end up glued to row labels ("Loans and advances to customers 7").
2. **No heading hierarchy.** Every heading Docling returned, across all four documents, has level 1. The ING PDF has 176 bookmarks over 5 levels, which gives the section path reliably.
3. **Not suitable for legislation.** Docling's Markdown export renumbers list items, so PSD2 Article 19 point "(a)" becomes "2. (a)" — this corrupts paragraph numbers that citations depend on. It found 115 article headings for PSD2's 117 articles.
4. **Legislation XHTML is exact and fast.** A standard-library parser finds all 117 PSD2 and 64 DORA articles, every paragraph and recital, and the Title/Chapter/Section path, in about 20 ms per act. XHTML has no page numbers; for legislation "Article 19(1)" is the citation that matters.
5. **PDF-based legislation parsing was fragile.** An earlier hand-written PDF parser had to tell 57 quoted article headings in PSD2 (from the acts it amends) from real ones, and structural headings are set in the same small font as footnotes.

Full ING report (412 pages) was estimated at 5–8 minutes on this machine.

## Full run (2026-12-02, implemented pipeline, same machine)

| Document | Parse | Chunks | Notes |
|---|---|---|---|
| PSD2 (XHTML) | < 0.1 s | 328 | 117 articles, 113 recitals, 2 annexes |
| DORA (XHTML) | < 0.1 s | 314 | 64 articles, 106 recitals |
| ING Annual Report 2025 (PDF) | 1,030 s (17 min) | 2,219 (353 tables) | 176 bookmarks → 155 sections; embedding ≈ 5 min on CPU |

- **The estimate was off by 2–3×.** The full report has far more tables than the 60 sampled pages, and table structure recognition dominates the time. Large reports take tens of minutes on a laptop CPU, which supports keeping parsing in a background worker and never repeating it.
- **Cells are sometimes dropped from tables.** Docling warned on 27 of 293 tables: 26 lost 1–9 cells (58 in total), and one lost 410 of 511, which is effectively a failed table. Docling does not report which page. A table-quality check (comparing each table's numbers with the PDF text layer) belongs in the evaluation.
- **Crash recovery worked for real.** The first worker was killed mid-parse; the document stayed `processing` under the dead lease, and a new worker reclaimed it once the lease expired and completed it on attempt 2.
- **Re-chunking reused the stored parse.** Chunker v2 (no fragments under short sub-headings; locators cite the bookmark section) was applied to all three documents without running Docling again.

## Consequences

- Docling runs only in the ingestion worker image; the API image stays small.
- Parsing is the slow step and is never repeated for the same file and parser version; chunking and embedding can be re-run from the stored parse.
- Docling table cells can carry footnote/note markers; the chunker keeps tables whole with their caption and section path.
- Docling items labelled `document_index` (tables of contents) are dropped.
- PyMuPDF (AGPL) is no longer needed in the main path.
