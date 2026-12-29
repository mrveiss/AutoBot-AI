# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Table-ingest guards (#14970).

PDF table extraction ran on every PDF (`extraction.py::_pdf_tables`, #14232) and
reached no ingest path: `content_extraction.py` and `document_parser.py` both
returned `extracted.text` and dropped `extracted.tables` on the floor for PDF,
while DOCX forked its own local join. `render_tables`/`render_text_and_tables`
(`media/document/ingest_text.py`) are the one renderer every table-bearing
consumer now shares.

DOCX fixtures run locally (`python-docx` is present). PDF fixtures need `pypdf`
and `pdfplumber`, neither installed in this sandbox — those tests are written
against the same real-fixture pattern the merged #13893/#14232 suites use and
are marked `importorskip`, so they run in CI, not here.
"""

import asyncio
import io

import pytest

from autobot_shared.ssot_config import config
from file_readers.pdf.reader import parse_pdf_file as parse_pdf
from file_readers.word.reader import extract_docx
from file_readers.word.reader import parse_word_file as parse_docx
from knowledge.connectors.content_extraction import extract_text_from_docx, extract_text_from_pdf
from media.document.extraction import ExtractedDocument, PageText, render_plain
from media.document.ingest_text import (
    DEFAULT_MAX_TABLE_CHARS,
    TABLE_SECTION_MARKER,
    max_table_chars,
    render_tables,
    render_text_and_tables,
    with_tables_on_pages,
)
from utils.document_extractors import DocumentExtractor


def _docx_bytes_with_table() -> bytes:
    pytest.importorskip("docx", reason="python-docx needed to synthesize a DOCX fixture")
    from docx import Document

    doc = Document()
    doc.add_paragraph("Intro paragraph.")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Name"
    table.cell(0, 1).text = "Amount"
    table.cell(1, 0).text = "Widget"
    table.cell(1, 1).text = "5"
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def _pdf_bytes_with_table() -> bytes:
    """A PDF whose table has ruling lines, which is what pdfplumber's default
    layout-detection strategy needs to see a table at all (#14232) — an
    unstyled ``Table()`` renders as bare positioned text, indistinguishable
    from ordinary prose to pdfplumber's line/rectangle analysis.
    """
    pytest.importorskip("reportlab", reason="reportlab needed to synthesize a PDF fixture")
    pytest.importorskip("pypdf", reason="pypdf needed to read the PDF back")
    pytest.importorskip("pdfplumber", reason="pdfplumber needed to detect the table")
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=letter)
    table = Table([["Name", "Amount"], ["Widget", "5"]])
    table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 1, colors.black)]))
    doc.build([table])
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# render_tables / render_text_and_tables — pure, no optional deps
# ---------------------------------------------------------------------------


def test_render_tables_pipe_joins_cells_and_blank_joins_tables():
    tables = (
        [["Name", "Amount"], ["Widget", "5"]],
        [["Other"]],
    )
    rendered = render_tables(tables)
    assert rendered == "Name | Amount\nWidget | 5\n\nOther"


def test_render_tables_drops_rows_with_no_non_blank_cell():
    tables = ([["Name", "Amount"], ["", ""], ["Widget", "5"]],)
    rendered = render_tables(tables)
    assert "\n\n" not in rendered.replace("Widget | 5", "")  # no blank-row artifact
    assert rendered == "Name | Amount\nWidget | 5"


def test_render_tables_returns_empty_string_for_no_tables():
    assert render_tables(()) == ""


def test_render_text_and_tables_appends_marker_when_both_present():
    document = ExtractedDocument(format="docx", text="intro", tables=([["a", "b"]],), tables_attempted=True)
    rendered = render_text_and_tables(document)
    assert rendered == f"intro\n\n{TABLE_SECTION_MARKER}\na | b"


def test_render_text_and_tables_passes_text_through_when_no_tables():
    document = ExtractedDocument(format="docx", text="just text", tables=(), tables_attempted=True)
    assert render_text_and_tables(document) == "just text"


def test_render_text_and_tables_handles_table_only_document():
    """A table-only PDF/DOCX has empty ``text`` — the marker must not lead a blank line."""
    document = ExtractedDocument(format="pdf", text="", tables=([["a", "b"]],), tables_attempted=True)
    rendered = render_text_and_tables(document)
    assert rendered == f"{TABLE_SECTION_MARKER}\na | b"
    assert not rendered.startswith("\n")


# ---------------------------------------------------------------------------
# max_table_chars — configurable, not a literal
# ---------------------------------------------------------------------------


def test_max_table_chars_is_configurable_not_a_literal(monkeypatch):
    monkeypatch.setattr(config.misc, "document_max_table_chars", "", raising=False)
    assert max_table_chars() == DEFAULT_MAX_TABLE_CHARS

    monkeypatch.setattr(config.misc, "document_max_table_chars", "500", raising=False)
    assert max_table_chars() == 500


@pytest.mark.parametrize("bad", ["not-a-number", "-1", "0"])
def test_invalid_max_table_chars_falls_back_to_the_default(monkeypatch, bad):
    monkeypatch.setattr(config.misc, "document_max_table_chars", bad, raising=False)
    assert max_table_chars() == DEFAULT_MAX_TABLE_CHARS


def test_render_tables_is_bounded_by_max_table_chars(monkeypatch):
    monkeypatch.setattr(config.misc, "document_max_table_chars", "10", raising=False)
    tables = ([["a very long cell value that exceeds the configured bound"]],)
    rendered = render_tables(tables)
    assert len(rendered) == 10


# ---------------------------------------------------------------------------
# DOCX: every consumer folds tables in, identically (#14970 AC)
# ---------------------------------------------------------------------------


def test_docx_table_reaches_the_connector_ingest_path():
    text = extract_text_from_docx(_docx_bytes_with_table())
    assert TABLE_SECTION_MARKER in text
    assert "Widget | 5" in text


def test_docx_table_reaches_the_document_parser_ingest_path(tmp_path):
    path = tmp_path / "report.docx"
    path.write_bytes(_docx_bytes_with_table())

    parser_text = parse_docx(path, {})
    assert TABLE_SECTION_MARKER in parser_text
    assert "Widget | 5" in parser_text


def test_docx_table_text_is_identical_via_connector_and_parser_paths(tmp_path):
    """#14970 AC: the same table produces the same text down every ingest path."""
    raw = _docx_bytes_with_table()
    path = tmp_path / "report.docx"
    path.write_bytes(raw)

    assert extract_text_from_docx(raw) == parse_docx(path, {})


@pytest.mark.asyncio
async def test_docx_table_reaches_the_batch_ingest_path(tmp_path):
    path = tmp_path / "report.docx"
    await asyncio.to_thread(path.write_bytes, _docx_bytes_with_table())

    text = await DocumentExtractor.extract_from_docx(path)
    assert TABLE_SECTION_MARKER in text
    assert "Widget" in text and "Amount" in text


def test_docx_table_only_document_still_has_usable_content():
    """A table-only DOCX was already a successful extraction (#13884) — still is."""
    from docx import Document

    doc = Document()
    table = doc.add_table(rows=1, cols=1)
    table.cell(0, 0).text = "Solo cell"
    buffer = io.BytesIO()
    doc.save(buffer)

    extracted = extract_docx(buffer.getvalue())
    assert extracted.has_usable_content
    assert "Solo cell" in render_text_and_tables(extracted)


# ---------------------------------------------------------------------------
# PDF: needs pypdf + pdfplumber, absent from this sandbox — CI-only
# ---------------------------------------------------------------------------


def test_pdf_with_only_a_table_ingests_with_retrievable_content():
    """#14970 AC: a PDF containing only a table ingests with retrievable content."""
    text = extract_text_from_pdf(_pdf_bytes_with_table())
    assert TABLE_SECTION_MARKER in text
    assert "Widget" in text and "Amount" in text


def test_pdf_table_text_is_identical_via_connector_and_parser_paths(tmp_path):
    """#14970 AC: the same table produces the same text down every ingest path."""
    raw = _pdf_bytes_with_table()
    path = tmp_path / "report.pdf"
    path.write_bytes(raw)

    assert extract_text_from_pdf(raw) == parse_pdf(path, {})


# ---------------------------------------------------------------------------
# The knowledge upload (#15370)
# ---------------------------------------------------------------------------


def _paged(*tables: tuple[int, list]) -> ExtractedDocument:
    pages = (PageText(1, "first page"), PageText(2, ""), PageText(3, "third page"))
    numbers = tuple(number for number, _table in tables)
    cells = tuple(table for _number, table in tables)
    return ExtractedDocument(format="pdf", text="", pages=pages, page_count=3, tables=cells, table_pages=numbers)


def test_a_table_is_stored_on_the_page_it_stands_on():
    """Page 2 has no text of its own, so its table is what makes it a page with text."""
    document = with_tables_on_pages(_paged((1, [["a", "b"]]), (2, [["c", "d"]]), (2, [["e"]])))
    text, spans = render_plain(document.pages)
    assert {span.number: text[span.start : span.end] for span in spans} == {
        1: f"first page\n\n{TABLE_SECTION_MARKER}\na | b",
        2: f"{TABLE_SECTION_MARKER}\nc | d\n\ne",
        3: "third page",
    }


def test_the_size_bound_holds_for_the_tables_of_all_pages_together(monkeypatch):
    monkeypatch.setattr(config.misc, "document_max_table_chars", "7", raising=False)
    document = with_tables_on_pages(_paged((1, [["abcde"]]), (2, [["fghij"]]), (3, [["klmno"]])))
    rendered = [page.text for page in document.pages]
    assert rendered[0].endswith("\nabcde") and rendered[1] == f"{TABLE_SECTION_MARKER}\nfg"
    assert rendered[2] == "third page", "nothing is left for the last table, not even its heading"


def test_a_document_without_tables_keeps_its_pages():
    assert with_tables_on_pages(_paged()) == _paged()


def _docx_with_only_a_table(cell: str) -> bytes:
    pytest.importorskip("docx", reason="python-docx needed to synthesize a DOCX fixture")
    from docx import Document

    doc = Document()
    doc.add_table(rows=1, cols=1).cell(0, 0).text = cell
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def test_the_upload_takes_a_docx_that_is_only_a_table():
    from api.knowledge import _extract_file_content, _has_usable_content

    content, extracted = _extract_file_content("prices.docx", _docx_with_only_a_table("Solo cell"))
    assert content == f"{TABLE_SECTION_MARKER}\nSolo cell"
    assert _has_usable_content(content, extracted)


def test_the_upload_still_refuses_a_docx_whose_table_is_blank():
    from api.knowledge import _extract_file_content, _has_usable_content

    assert not _has_usable_content(*_extract_file_content("blank.docx", _docx_with_only_a_table(" ")))


@pytest.mark.parametrize(
    "table, on_pages, usable",
    [
        ([["", " "], ["", ""]], (1, 2, 3), False),  # a blank form on a scan
        ([["Page 1 of 3"]], (1, 2, 3), False),  # a stamp in a frame
        ([["Bates", "0001"]], (1, 2, 3), False),  # a stamp in a box of two
        ([["Name", "Amount"], ["Widget", "5"]], (1,), False),  # the other two pages were not read
        ([["Name", "Amount"], ["Widget", "5"]], (1, 3), True),
    ],
)
def test_a_stamped_scan_needs_tables_with_data_to_be_accepted(table, on_pages, usable):
    """The stamps make the text non-empty, so the text alone cannot refuse the scan (#13884)."""
    from api.knowledge import _has_usable_content

    pages = tuple(PageText(number, f"ABC-{number}") for number in (1, 2, 3))
    scan = ExtractedDocument(
        format="pdf", text="", pages=pages, page_count=3, tables=(table,) * len(on_pages), table_pages=on_pages
    )
    content, _spans = render_plain(with_tables_on_pages(scan).pages)
    assert content.strip() and _has_usable_content(content, scan) is usable


def test_the_upload_judges_a_pdf_by_its_own_text(monkeypatch):
    """Table text added to a page would count twice, and its heading too, and lift a scan over the limit."""
    import api.knowledge as uploads

    scan = _paged((1, [["ab"]]))
    monkeypatch.setattr(uploads, "_extract_pdf_document", lambda *_args: scan)
    monkeypatch.setattr(uploads, "verified_upload_extension", lambda *_args: ".pdf")
    content, extracted = uploads._extract_file_content("scan.pdf", b"")
    assert extracted == scan and TABLE_SECTION_MARKER in content


def test_the_upload_stores_a_pdf_table_with_its_page():
    from api.knowledge import _extract_file_content, _has_usable_content
    from knowledge.upload_pages import clean_upload_text

    content, extracted = _extract_file_content("report.pdf", _pdf_bytes_with_table())
    assert _has_usable_content(content, extracted)
    stored, metadata = clean_upload_text(content, extracted, lambda text: text)
    (span,) = metadata["page_spans"]
    assert span["page"] == 1 and "Widget | 5" in stored[span["start"] : span["end"]]
