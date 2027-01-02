# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Page-provenance guards (#13894).

The KB upload path stored PDF text carrying ``## Page N`` markers, which then went
straight into the embedding. Those markers are *structure*, not meaning: they
compete with the document's own words for similarity, and they are a poor way to
answer "which page did this fact come from" — recovering a page number by parsing
markers back out of retrieved text is fragile the moment a chunker splits between
a marker and its page.

Provenance now travels as character spans in fact metadata, with the stored text
marker-free. These tests pin the invariant that makes that safe: **the offsets
must index the exact string that was stored.**
"""

import io

import pytest

from knowledge.chunk_provenance import chunk_page_metadata, locate_chunks
from media.document.extraction import PAGE_SEPARATOR, PageSpan, PageText, extract_pdf, render_pages, render_plain


def _pdf(pages: list) -> bytes:
    pytest.importorskip("reportlab", reason="reportlab needed to synthesize PDF fixtures")
    from reportlab.pdfgen import canvas

    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer)
    for text in pages:
        pdf.drawString(72, 720, text)
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# The invariant everything else rests on
# ---------------------------------------------------------------------------


def test_spans_index_the_exact_text_that_was_rendered():
    """If offsets and text ever disagree, every citation silently points elsewhere."""
    pages = (PageText(1, "alpha content"), PageText(2, "beta content"), PageText(3, "gamma"))
    text, spans = render_plain(pages)

    for span, page in zip(spans, pages):
        assert text[span.start : span.end] == page.text


def test_spans_still_index_correctly_when_pages_are_skipped():
    """Empty pages are dropped from the text; the surviving offsets must still land."""
    pages = (PageText(1, "first"), PageText(2, "   "), PageText(3, "third"))
    text, spans = render_plain(pages)

    assert [span.number for span in spans] == [1, 3], "page 2 carried nothing"
    for span in spans:
        assert text[span.start : span.end].strip()
    assert text[spans[1].start : spans[1].end] == "third"


def test_rendered_text_carries_no_markers():
    text, _spans = render_plain((PageText(1, "body"), PageText(2, "more")))
    assert "## Page" not in text
    # ...whereas the marker renderer still does, for callers that want it.
    assert "## Page 1" in render_pages((PageText(1, "body"),))


def test_plain_and_marker_renderings_cover_the_same_pages():
    """The two renderers must not disagree about which pages exist."""
    pages = (PageText(1, "a"), PageText(2, "  "), PageText(3, "c"))
    _plain, spans = render_plain(pages)
    marked = render_pages(pages)

    for span in spans:
        assert f"## Page {span.number}" in marked
    assert "## Page 2" not in marked


# ---------------------------------------------------------------------------
# Chunk mapping
# ---------------------------------------------------------------------------


def _pages_of(pages: list[str], chunks: list[str]) -> list:
    """The pages that the ingest records for each of *chunks*; None where it records none."""
    text, spans = render_plain([PageText(n, page) for n, page in enumerate(pages, start=1)])
    metadata = {"page_spans": [span.as_metadata() for span in spans]}
    recorded = [chunk_page_metadata(metadata, offsets) for offsets in locate_chunks(text, chunks)]
    return [entry.get("pages_with_text") for entry in recorded]


def test_identical_boilerplate_does_not_collapse_onto_the_first_page():
    """A find() from zero attributes every recurring header to page 1."""
    assert _pages_of(["CONFIDENTIAL"] * 3, ["CONFIDENTIAL"] * 3) == [[1], [2], [3]]


def test_a_chunk_spanning_a_break_reports_both_pages():
    """Reporting only the first would mis-cite half the chunk's content."""
    assert _pages_of(["aaa", "bbb"], ["aaa bbb"]) == [[1, 2]]


def test_a_chunk_that_is_not_in_the_text_reports_no_page_rather_than_a_wrong_one():
    assert _pages_of(["original text"], ["words the chunker invented"]) == [None]


# ---------------------------------------------------------------------------
# End to end, through the real extractor and the upload metadata helper
# ---------------------------------------------------------------------------


def test_real_pdf_offsets_resolve_to_the_right_pages():
    extracted = extract_pdf(_pdf(["page one body", "page two body", "page three body"]))
    text, spans = render_plain(extracted.pages)

    for span in spans:
        recovered = text[span.start : span.end]
        assert f"page {['one', 'two', 'three'][span.number - 1]}" in recovered


def test_upload_metadata_offsets_index_the_stored_content():
    """The end-to-end invariant: metadata offsets must match what was stored."""
    from knowledge.upload_content import extract_file_content
    from knowledge.upload_pages import page_provenance_metadata as _page_provenance_metadata

    raw = _pdf(["alpha page", "beta page"])
    stored_content, extracted = extract_file_content("doc.pdf", raw)
    metadata = _page_provenance_metadata(extracted)

    assert metadata["page_count"] == 2
    assert metadata["pages_with_text"] == [1, 2]
    for entry in metadata["page_spans"]:
        recovered = stored_content[entry["start"] : entry["end"]]
        assert recovered.strip(), "a stored span must resolve to real text"
        assert "## Page" not in recovered


def test_stored_upload_content_has_no_page_markers():
    from knowledge.upload_content import extract_file_content

    stored_content, _extracted = extract_file_content("doc.pdf", _pdf(["body one", "body two"]))
    assert "## Page" not in stored_content
    assert "body one" in stored_content


def test_unpaginated_formats_get_no_fabricated_page_metadata():
    """A DOCX has no pages; `page: 1` would be an invented citation."""
    from knowledge.upload_pages import page_provenance_metadata as _page_provenance_metadata
    from media.document.extraction import ExtractedDocument

    assert _page_provenance_metadata(ExtractedDocument(format="docx", text="content")) == {}
    assert _page_provenance_metadata(None) == {}


def test_span_metadata_round_trips():
    span = PageSpan(number=7, start=10, end=25)
    assert span.as_metadata() == {"page": 7, "start": 10, "end": 25}


def test_separator_is_shared_so_offsets_are_reproducible():
    """Offsets are stored; a renderer that changed its separator would break them."""
    text, spans = render_plain((PageText(1, "a"), PageText(2, "b")), separator=PAGE_SEPARATOR)
    assert text == f"a{PAGE_SEPARATOR}b"
    assert spans[1].start == 1 + len(PAGE_SEPARATOR)
