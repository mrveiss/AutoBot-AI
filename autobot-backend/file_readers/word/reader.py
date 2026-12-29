# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The Word (.docx) reader (#23845). Legacy .doc is another format and is read by the office package."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any, Dict, List

from autobot_shared.file_types_contract import FileType
from media.document.extraction import DocumentDependencyError, DocumentExtractionError, ExtractedDocument
from media.document.ingest_text import TABLE_SECTION_MARKER, render_tables, render_text_and_tables

_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def extract_docx(raw: bytes) -> ExtractedDocument:
    """Extract paragraphs, tables and core properties from a DOCX."""
    try:
        from docx import Document as DocxDocument
    except ImportError as exc:  # pragma: no cover - dependency is pinned
        raise DocumentDependencyError("DOCX support requires the python-docx library") from exc

    try:
        doc = DocxDocument(io.BytesIO(raw))
        paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
        tables = tuple(_docx_table(table) for table in doc.tables)
    except Exception as exc:
        raise DocumentExtractionError(f"Failed to parse DOCX: {exc}") from exc

    return ExtractedDocument(
        format="docx",
        text="\n".join(paragraphs),
        tables=tables,
        info=_docx_info(doc),
        tables_attempted=True,
    )


def _docx_table(table: Any) -> List[List[str]]:
    """Render one DOCX table as rows of cell strings."""
    return [[cell.text.strip() for cell in row.cells] for row in table.rows]


def _docx_info(doc: Any) -> Dict[str, str]:
    """Read DOCX core properties, tolerating documents that carry none."""
    try:
        props = doc.core_properties
        return {
            "title": props.title or "",
            "author": props.author or "",
            "subject": props.subject or "",
            "keywords": props.keywords or "",
        }
    except Exception:
        return {}


def word_layout(extracted: ExtractedDocument) -> str:
    """Paragraphs a blank line apart, then the tables: how ``DocumentExtractor`` writes a Word document out."""
    paragraphs = [line for line in extracted.text.split("\n") if line.strip()]
    sections = ["\n\n".join(paragraphs)] if paragraphs else []
    table_text = render_tables(extracted.tables)
    if table_text:
        sections += [TABLE_SECTION_MARKER, table_text]
    return "\n\n".join(sections)


def read_word_type(raw: bytes, filename: str) -> ExtractedDocument:
    return extract_docx(raw)


def parse_word_file(file_path: Path, metadata: Dict) -> str:
    """Extract text and tables from DOCX via the canonical extractor (#13893).

    Used to join tables with its own local logic; now shares the renderer
    every table-bearing consumer uses (#14970), so identical tables produce
    identical text regardless of which caller found them.
    """
    extracted = extract_docx(file_path.read_bytes())
    paragraphs = [line for line in extracted.text.split("\n") if line.strip()]

    metadata["paragraph_count"] = len(paragraphs)
    metadata["table_count"] = len(extracted.tables)

    return render_text_and_tables(extracted)


FILE_TYPES = (
    FileType(
        name="docx",
        extensions=(".docx",),
        media_types=(_MEDIA_TYPE,),
        category="document",
        read=read_word_type,
        parse=parse_word_file,
        upload_extensions=(".docx",),
        layout=word_layout,
    ),
)
