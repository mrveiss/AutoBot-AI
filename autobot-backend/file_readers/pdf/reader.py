# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The PDF reader (#23845). The pypdf extraction itself stays in ``media.document.extraction``."""

from __future__ import annotations

from pathlib import Path
from typing import Dict

from autobot_shared.file_types_contract import FileType
from media.document.extraction import ExtractedDocument, extract_pdf
from media.document.ingest_text import render_text_and_tables


def read_pdf_type(raw: bytes, filename: str) -> ExtractedDocument:
    return extract_pdf(raw)


def parse_pdf_file(file_path: Path, metadata: Dict) -> str:
    """Extract text from PDF via the canonical extractor (#13893).

    Used to carry its own pypdf loop with a ``--- Page N ---`` marker; now
    shares the one implementation and the one ``## Page N`` convention.
    Tables fold into the same string via the shared renderer (#14970) —
    used to be dropped outright here, unlike the DOCX path below.
    """
    extracted = extract_pdf(file_path.read_bytes())
    metadata["page_count"] = extracted.page_count
    metadata["table_count"] = len(extracted.tables)
    return render_text_and_tables(extracted)


FILE_TYPES = (
    FileType(
        name="pdf",
        extensions=(".pdf",),
        media_types=("application/pdf",),
        category="document",
        read=read_pdf_type,
        parse=parse_pdf_file,
        upload_extensions=(".pdf",),
        layout=render_text_and_tables,
    ),
)
