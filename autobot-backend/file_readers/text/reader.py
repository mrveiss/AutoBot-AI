# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Plain text, JSON and HTML (#23845).

The base decodes these by their category: UTF-8 rules, JSON re-serialising and HTML sanitising stay with it.
"""

from __future__ import annotations

from autobot_shared.file_types_contract import FileType
from media.document.extraction import ExtractedDocument, extract_plain_text
from utils.file_categorization import HTML_EXTENSIONS


def read_plain_type(raw: bytes, filename: str) -> ExtractedDocument:
    return extract_plain_text(raw)


FILE_TYPES = (
    FileType(
        name="text",
        extensions=(".txt", ".md", ".rst", ".markdown", ".text", ".csv"),
        media_types=("text/plain", "text/markdown", "text/csv"),
        category="text",
        read=read_plain_type,
        upload_extensions=(".txt", ".md", ".csv"),
    ),
    FileType(
        name="json",
        extensions=(".json",),
        media_types=("application/json",),
        category="data",
        read=read_plain_type,
        upload_extensions=(".json",),
    ),
    FileType(
        name="html",
        extensions=tuple(sorted(HTML_EXTENSIONS)),
        media_types=("text/html",),
        category="markup",
        read=read_plain_type,
        upload_extensions=(".html",),
    ),
)
