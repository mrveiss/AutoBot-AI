# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The text that an ingest path stores: a document's tables rendered once, the same way everywhere (#14970).

``render_tables`` is the one table renderer. ``render_text_and_tables`` puts the tables after a document's text;
``with_tables_on_pages`` puts each PDF table on its own page, so that the page spans of the stored text cover it
(#15370). Everything here is a pure consumer of ``extraction.py``, never the reverse, so there is no circular import.

Which page a chunk came from is not answered here but where chunks are made, in ``knowledge/chunk_provenance.py``
(#18407). It replaced the page lookups that this module held and nothing called (#15374).
"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Any, Dict, List, Sequence

from autobot_shared.env_utils import blank_to_none
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config
from media.document.extraction import PAGE_MARKER_TEMPLATE, ExtractedDocument

logger = get_logger(__name__)

# The one table-section marker (#14970). ``document_parser.py``'s DOCX path
# already used this exact heading; every other table-bearing consumer adopts it
# rather than inventing its own.
TABLE_SECTION_MARKER = "--- Tables ---"


def strip_page_markers(text: str, marker: str = PAGE_MARKER_TEMPLATE) -> str:
    """Remove canonical page markers from rendered text.

    Consumers that want prose without structural markers — an embedding input,
    for instance — use this rather than re-extracting with a different renderer.
    """
    pattern = re.escape(marker).replace(r"\{number\}", r"\d+")
    return re.sub(rf"^{pattern}\n?", "", text, flags=re.MULTILINE)


DEFAULT_MAX_TABLE_CHARS = 20_000


def max_table_chars() -> int:
    """Resolve the rendered-table-text size bound from config (#14970).

    Cell-by-cell rendering of a table-dense document (invoices, financial
    statements) can produce far more text than the page count suggests. This
    bounds the *rendered* text the same way ``max_table_pages`` (in
    ``extraction.py``) bounds the *extraction* work, so one document cannot
    dominate chunk volume.
    """
    raw = blank_to_none(config.misc.document_max_table_chars)
    if raw is None:
        return DEFAULT_MAX_TABLE_CHARS
    try:
        value = int(raw)
    except ValueError:
        logger.warning(
            "AUTOBOT_DOCUMENT_MAX_TABLE_CHARS=%r is not an integer; using %d",
            raw,
            DEFAULT_MAX_TABLE_CHARS,
        )
        return DEFAULT_MAX_TABLE_CHARS
    if value <= 0:
        logger.warning(
            "AUTOBOT_DOCUMENT_MAX_TABLE_CHARS=%d is not positive; using %d",
            value,
            DEFAULT_MAX_TABLE_CHARS,
        )
        return DEFAULT_MAX_TABLE_CHARS
    return value


def render_tables(tables: Sequence[Sequence[Sequence[str]]]) -> str:
    """Render extracted tables as pipe-joined rows, identical for every format.

    ``_pdf_tables``/``_normalize_table`` and ``_docx_table`` (both in
    ``extraction.py``) already agree on shape (a tuple of tables, each a list
    of rows, each row a list of cell strings) — this is the one place that
    turns that shape into text, so a consumer no longer invents its own join
    (#14970). Rows with no non-blank cell are dropped; the whole result is
    bounded by :func:`max_table_chars`.
    """
    if not tables:
        return ""
    rendered_tables = []
    for table in tables:
        rows = [" | ".join(row) for row in table if any(cell.strip() for cell in row)]
        if rows:
            rendered_tables.append("\n".join(rows))
    rendered = "\n\n".join(rendered_tables)
    limit = max_table_chars()
    if len(rendered) > limit:
        logger.warning("Rendered table text truncated from %d to %d characters (#14970)", len(rendered), limit)
        rendered = rendered[:limit]
    return rendered


def _append_tables(text: str, table_text: str) -> str:
    if not table_text:
        return text
    section = f"{TABLE_SECTION_MARKER}\n{table_text}"
    return f"{text}\n\n{section}" if text.strip() else section


def render_text_and_tables(document: ExtractedDocument) -> str:
    """Fold a document's tables into its flattened text, once.

    PDF dropped tables outright and DOCX forked its own join — this is the one
    place both go through, so identical tables produce identical text down
    every ingest path (#14970). The page-marker text stays untouched: this
    only appends a table section, never wraps ``ExtractedDocument.text``.
    """
    return _append_tables(document.text, render_tables(document.tables))


def with_tables_on_pages(document: ExtractedDocument) -> ExtractedDocument:
    """*document* with each table at the end of the page it stands on (#15370).

    For a caller that stores page spans: a table that follows the last page belongs to no page, and a passage from
    it could not be cited. The size bound of :func:`max_table_chars` holds for all pages together.
    """
    tables_of: Dict[int, List[Any]] = {}
    for number, table in zip(document.table_pages, document.tables):
        tables_of.setdefault(number, []).append(table)
    left = max_table_chars()
    pages = []
    for page in document.pages:
        whole = render_tables(tables_of.get(page.number, ()))
        table_text = whole[:left]
        if len(table_text) < len(whole):
            logger.warning("Tables of page %d cut from %d to %d characters", page.number, len(whole), len(table_text))
        left -= len(table_text)
        pages.append(replace(page, text=_append_tables(page.text, table_text)))
    return replace(document, pages=tuple(pages))
