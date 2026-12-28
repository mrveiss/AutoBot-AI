# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The extensions and media types the base has always read, so losing a declaration never frees them (#23845).

A package declares its types; this list reads nothing. It is what stays *claimed* when a declaration cannot be
read at all (a missing or unreadable ``plugin.json``), so such a file is refused and not decoded as plain text.
A test holds it equal to what the built-in packages declare.
"""

from __future__ import annotations

from utils.file_categorization import HTML_EXTENSIONS

_OOXML = "application/vnd.openxmlformats-officedocument."
_ODF = "application/vnd.oasis.opendocument."

#: ``{type name: (extensions, media types)}``; the first of each is the type's own.
KNOWN_FILE_TYPES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "pdf": ((".pdf",), ("application/pdf",)),
    "docx": ((".docx",), (_OOXML + "wordprocessingml.document",)),
    "doc": ((".doc",), ("application/msword",)),
    "xlsx": ((".xlsx",), (_OOXML + "spreadsheetml.sheet",)),
    "pptx": ((".pptx", ".ppt"), (_OOXML + "presentationml.presentation", "application/vnd.ms-powerpoint")),
    "odt": ((".odt",), (_ODF + "text",)),
    "ods": ((".ods",), (_ODF + "spreadsheet",)),
    "odp": ((".odp",), (_ODF + "presentation",)),
    "odg": ((".odg",), (_ODF + "graphics",)),
    "text": ((".txt", ".md", ".rst", ".markdown", ".text", ".csv"), ("text/plain", "text/markdown", "text/csv")),
    "json": ((".json",), ("application/json",)),
    "html": (tuple(sorted(HTML_EXTENSIONS)), ("text/html",)),
}
