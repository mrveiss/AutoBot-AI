# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Shared content-extraction helpers for knowledge connectors.

Pure, provider-agnostic utilities that were byte-identical across the Google
Drive and OneDrive connectors .
Extracted here so every connector imports a single implementation (#9794
duplication sweep) instead of carrying its own copy.
"""

from autobot_shared.file_types_contract import TEXT_CATEGORIES
from autobot_shared.logging_manager import get_logger
from autobot_shared.secret_redaction import redact_content
from file_type_registry import file_types
from media.document.extraction import DocumentExtractionError, ExtractedDocument, extract_pdf
from media.document.ingest_text import render_text_and_tables
from utils.text_decoding import decode_by_category

logger = get_logger(__name__)


def extract_text_from_docx(content_bytes: bytes) -> str | None:
    """Extract text from Word .docx file, tables included (#14970).

    Connectors ingest in bulk, so a single unreadable file must not abort a sync:
    a failure gives None, and "" means the file holds no text.

    #13708: the returned text is what every connector persists and indexes into
    Chroma, so a credential-shaped span (a pasted API key, a signup password) is
    masked here, before it ever reaches that pipeline -- a vector-store copy
    cannot be revoked the way a vault row can.
    """
    try:
        extracted = file_types.require_named("docx").read(content_bytes, "")
        return redact_content(render_text_and_tables(extracted))
    except DocumentExtractionError as exc:
        logger.warning("Failed to extract text from DOCX: %s", exc)
        return None


def extract_typed_text(content_bytes: bytes, extension: str, *, documents: bool = False) -> str | None:
    """Redacted text of a file the registry's types read, or None when the caller's own handling applies.

    A type a plugin or an installed package added is read here; with *documents*, so is every type whose bytes
    are not text. A text-like category is decoded by the base, never by the type's reader.

    "" is a file with no text in it. A reader that failed raises ``DocumentExtractionError``.
    """
    file_type = file_types.added_type(extension)
    if file_type is None and documents:
        file_type = file_types.document_type(extension)
    if file_type is None:
        return None
    if file_type.category in TEXT_CATEGORIES:
        return redact_content(decode_by_category(content_bytes, file_type.category))
    try:
        return redact_content(render_text_and_tables(file_type.read(content_bytes, f"file{extension}")))
    except DocumentExtractionError as exc:
        logger.warning("Failed to extract text from a %s file: %s", file_type.name, exc)
        raise


def extract_pdf_document(content_bytes: bytes) -> ExtractedDocument | None:
    """Extract a PDF's structured result, or ``None`` on a parse failure.

    Kept distinct from :func:`extract_text_from_pdf`: a caller that needs to
    tell a page-number/Bates-stamped scan (text present, nothing usable) from
    real content needs the per-page structure ``has_usable_text_layer`` reads,
    not just the flattened string (#13884).
    """
    try:
        return extract_pdf(content_bytes)
    except DocumentExtractionError as exc:
        logger.warning("Failed to extract text from PDF: %s", exc)
        return None


def extract_text_from_pdf(content_bytes: bytes) -> str:
    """Extract text from PDF file, tables included (#14970).

    Previously ran ``PyPDF2``, which is unmaintained, while the repo pins
    ``pypdf`` as a security update — so Drive/OneDrive ingestion used the library
    the rest of the codebase had deliberately moved off (#13893). Now shares the
    canonical extractor, which emits the same ``## Page N`` markers this
    connector already used. Tables were previously dropped outright; they now
    fold into the same string via the shared renderer, same as DOCX.

    #13708: redacted for the same reason ``extract_text_from_docx`` is -- this
    text is what gets persisted and indexed, and a credential embedded in it
    would be indexed in the clear otherwise.
    """
    extracted = extract_pdf_document(content_bytes)
    return redact_content(render_text_and_tables(extracted)) if extracted else ""
