# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""pypdf 7 contract for the one PDF extraction path (#21699, #23619).

The repo only uses ``PdfReader``, ``.pages``, ``.metadata`` and
``extract_text``; this pins those three surfaces on the 7.x line so a future
major bump that changes them fails here and not in production ingest.
"""

import io

import pytest

pypdf = pytest.importorskip("pypdf", reason="pypdf is required for PDF extraction")

from media.document.extraction import extract_pdf  # noqa: E402


def _blank_pdf_with_metadata(pages: int) -> bytes:
    writer = pypdf.PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    writer.add_metadata({"/Title": "Quarterly", "/Author": "mrveiss"})
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def test_pypdf_is_on_the_seven_line_that_clears_the_advisory():
    major, minor = (int(part) for part in pypdf.__version__.split(".")[:2])
    assert (7, 2) <= (major, minor) < (8, 0)  # constraints/shared.txt: pypdf>=7.2.0,<8


def test_pages_are_counted_and_textless_pages_are_kept():
    result = extract_pdf(_blank_pdf_with_metadata(3))
    assert result.page_count == 3
    assert [page.text for page in result.pages] == ["", "", ""]


def test_metadata_keys_are_normalised():
    info = extract_pdf(_blank_pdf_with_metadata(1)).info
    assert info["title"] == "Quarterly"
    assert info["author"] == "mrveiss"
