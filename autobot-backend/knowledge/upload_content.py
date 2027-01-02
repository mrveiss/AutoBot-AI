# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What an uploaded document must pass, and how its text is read (#549, #19088, #13884, #24407).

The upload gate, the per-format text extraction and the "is there anything to store" check. They live here, not
in ``api/knowledge.py``, so that a caller with no request (the watch folder) uses the same ones.
"""

import json
import os
from typing import TYPE_CHECKING

from autobot_shared.logging_manager import get_logger
from knowledge.upload_limit import MAX_FILE_SIZE_BYTES, MAX_FILE_SIZE_MB
from knowledge.upload_office import OFFICE_EXTENSIONS, extract_office_upload, verified_upload_extension
from knowledge.upload_rejections import UploadRejection, UploadRejectionCode
from security.upload_filename_policy import is_safe_file

if TYPE_CHECKING:
    from media.document.extraction import ExtractedDocument

logger = get_logger(__name__)

ALLOWED_EXTENSIONS = {".txt", ".md", ".pdf", ".docx", ".json", ".csv", ".html"} | OFFICE_EXTENSIONS  # #16775


def require_safe_kb_name(filename: str) -> None:
    """The one KB upload-name gate: the canonical policy, with the KB's own stable rejection codes (#19088)."""
    if is_safe_file(filename, ALLOWED_EXTENSIONS):
        return
    if os.path.splitext(filename.lower())[1] not in ALLOWED_EXTENSIONS:
        allowed = sorted(ALLOWED_EXTENSIONS)
        raise UploadRejection(
            UploadRejectionCode.UNSUPPORTED_TYPE,
            f"File type not allowed. Allowed: {', '.join(allowed)}",
            allowed=allowed,
        )
    raise UploadRejection(UploadRejectionCode.INVALID_FILENAME, "Invalid filename")


def validate_file_upload(filename: str, file_size: int) -> None:
    """
    Validate file upload for security (Issue #549 Code Review: Security fix).

    Args:
        filename: Original filename
        file_size: Size in bytes

    Raises:
        HTTPException: If validation fails
    """

    # Check file size
    if file_size > MAX_FILE_SIZE_BYTES:
        raise UploadRejection(
            UploadRejectionCode.TOO_LARGE,
            f"File too large. Maximum size is {MAX_FILE_SIZE_MB}MB",
            max_mb=MAX_FILE_SIZE_MB,
        )

    require_safe_kb_name(filename)


def _fallback_html_strip(html_content: str) -> tuple:
    """
    Fallback HTML stripping using HTMLParser when _HtmlTextExtractor fails.

    Uses the same _in_script/_in_style suppression pattern as
    _HtmlTextExtractor so script/style content never leaks into output.
    Avoids bare ``<[^>]+>`` regex (CodeQL py/bad-tag-filter).

    Issue #3214.

    Args:
        html_content: Raw HTML content

    Returns:
        Tuple of (plain_text, empty_title)
    """
    import re
    from html import unescape
    from html.parser import HTMLParser

    class _TagStripper(HTMLParser):
        def __init__(self):
            super().__init__()
            self._parts: list[str] = []
            self._in_script = False
            self._in_style = False

        def handle_starttag(self, tag, attrs):
            tag_lower = tag.lower()
            if tag_lower == "script":
                self._in_script = True
            elif tag_lower == "style":
                self._in_style = True

        def handle_endtag(self, tag):
            tag_lower = tag.lower()
            if tag_lower == "script":
                self._in_script = False
            elif tag_lower == "style":
                self._in_style = False

        def handle_data(self, data: str):
            if not self._in_script and not self._in_style:
                self._parts.append(data)

        def get_text(self) -> str:
            return " ".join(self._parts)

    stripper = _TagStripper()
    stripper.feed(html_content)
    text = unescape(stripper.get_text())
    return re.sub(r"\s+", " ", text).strip(), ""


class _HtmlTextExtractor:
    """
    HTML parser that extracts text content and title.

    Skips script and style tag content for safe text extraction.
    Issue #620.
    """

    def __init__(self):
        from html.parser import HTMLParser

        self._parser = HTMLParser()
        self._parser.handle_starttag = self._handle_starttag
        self._parser.handle_endtag = self._handle_endtag
        self._parser.handle_data = self._handle_data
        self.text_parts = []
        self.title = ""
        self._in_script = False
        self._in_style = False
        self._in_title = False

    def _handle_starttag(self, tag, attrs):
        tag_lower = tag.lower()
        if tag_lower == "script":
            self._in_script = True
        elif tag_lower == "style":
            self._in_style = True
        elif tag_lower == "title":
            self._in_title = True

    def _handle_endtag(self, tag):
        tag_lower = tag.lower()
        if tag_lower == "script":
            self._in_script = False
        elif tag_lower == "style":
            self._in_style = False
        elif tag_lower == "title":
            self._in_title = False

    def _handle_data(self, data):
        if self._in_title:
            self.title = data.strip()
        elif not self._in_script and not self._in_style:
            text = data.strip()
            if text:
                self.text_parts.append(text)

    def feed(self, html_content: str):
        """Feed HTML content to the parser. Issue #620."""
        self._parser.feed(html_content)


def sanitize_html_content(html_content: str) -> tuple:
    """
    Safely extract text and title from HTML content.

    Uses html.parser for safe HTML processing instead of regex.
    Issue #549 Code Review: Security fix.

    Args:
        html_content: Raw HTML content

    Returns:
        Tuple of (plain_text, extracted_title)
    """
    extractor = _HtmlTextExtractor()
    try:
        extractor.feed(html_content)
    except Exception:
        return _fallback_html_strip(html_content)

    plain_text = " ".join(extractor.text_parts)
    return plain_text, extractor.title


def _extract_pdf_document(filename: str, file_content: bytes) -> "ExtractedDocument":
    """
    Extract the structured result from a PDF file.

    Issue #620. Returns the structured :class:`ExtractedDocument` rather than
    its flattened text so the caller can consult ``has_usable_text_layer``
    instead of a ``.strip()`` check a page-number-stamped scan would pass
    (#13884) — and so ``_no_text_rejection`` can reuse this parse instead of
    running a second one (#13884 review).

    Args:
        filename: Name of the file for error logging
        file_content: Raw PDF bytes

    Returns:
        The structured extraction

    Raises:
        HTTPException: If pypdf library is missing or parsing fails
    """
    from media.document.extraction import DocumentDependencyError, DocumentExtractionError, extract_pdf

    try:
        return extract_pdf(file_content)
    except DocumentDependencyError as e:
        logger.error("PDF support unavailable for %s: %s", filename, e)
        raise UploadRejection(
            UploadRejectionCode.PARSER_UNAVAILABLE, "PDF support requires pypdf library", library="pypdf"
        )
    except DocumentExtractionError as e:
        logger.error("PDF parse error for %s: %s", filename, e)
        raise UploadRejection(UploadRejectionCode.PARSE_FAILED, "Failed to parse PDF file", format="pdf")


def _extract_docx_document(filename: str, file_content: bytes) -> "ExtractedDocument":
    """
    Extract the structured result from a DOCX file.

    Issue #620. Structured for the same reason as :func:`_extract_pdf_document`
    — a DOCX whose content is entirely a table has no text layer but is a
    successful extraction, which only the structured result can say (#13884).

    Args:
        filename: Name of the file for error logging
        file_content: Raw DOCX bytes

    Returns:
        The structured extraction

    Raises:
        HTTPException: If python-docx library is missing or parsing fails
    """
    from media.document.extraction import DocumentDependencyError, DocumentExtractionError, extract_docx

    try:
        return extract_docx(file_content)
    except DocumentDependencyError as e:
        logger.error("DOCX support unavailable for %s: %s", filename, e)
        raise UploadRejection(
            UploadRejectionCode.PARSER_UNAVAILABLE, "DOCX support requires python-docx library", library="python-docx"
        )
    except DocumentExtractionError as e:
        logger.error("DOCX parse error for %s: %s", filename, e)
        raise UploadRejection(UploadRejectionCode.PARSE_FAILED, "Failed to parse DOCX file", format="docx")


def extract_file_content(filename: str, file_content: bytes) -> "tuple[str, ExtractedDocument | None]":
    """
    Extract text content from uploaded file based on extension.

    Args:
        filename: Name of the file (used to determine extension)
        file_content: Raw file bytes

    Returns:
        The flattened text, plus the structured extraction for pdf/docx
        (``None`` for formats with no page/table structure) so the caller can
        tell a stamped scan or a table-only document from genuinely empty
        content instead of relying on ``text.strip()`` alone (#13884).

    Raises:
        HTTPException: If file cannot be parsed or library is missing
    """

    ext = verified_upload_extension(filename, file_content)  # #16773: the bytes outrank the name

    if ext in OFFICE_EXTENSIONS:
        return extract_office_upload(filename, file_content, ext), None

    if ext in {".txt", ".md", ".csv"}:
        return file_content.decode("utf-8", errors="replace"), None

    if ext == ".html":
        html_text = file_content.decode("utf-8", errors="replace")
        content, _ = sanitize_html_content(html_text)
        return content, None

    if ext == ".json":
        try:
            data = json.loads(file_content.decode("utf-8"))
            return json.dumps(data, indent=2), None
        except json.JSONDecodeError:
            return file_content.decode("utf-8", errors="replace"), None

    if ext == ".pdf":
        extracted = _extract_pdf_document(filename, file_content)
        # #13894: store the text *without* page markers. `## Page 7` is structure,
        # not meaning, and it competes with the document's own words for
        # similarity once embedded. The page numbers travel as metadata instead —
        # see page_provenance_metadata, which derives its offsets from the same
        # pure render of the same pages, so they always index this exact string.
        from media.document.extraction import render_plain
        from media.document.ingest_text import with_tables_on_pages

        plain_text, _spans = render_plain(with_tables_on_pages(extracted).pages)
        return plain_text, extracted  # as read: the table text must not count as a page's own (#13884)

    if ext == ".docx":
        from media.document.ingest_text import render_text_and_tables

        extracted = _extract_docx_document(filename, file_content)
        return render_text_and_tables(extracted), extracted

    # Default: treat as text
    return file_content.decode("utf-8", errors="replace"), None


def has_usable_content(content: str, extracted: "ExtractedDocument | None") -> bool:
    """Decide whether an upload has anything worth storing (#13884).

    A page-number/Bates stamp on every page of a scan passes ``content.strip()``
    — every page technically "has text". For pdf/docx, consult the structured
    extraction's ratio + per-page character floor instead of the flattened
    string; other formats (no structure available) keep the plain check. Tables
    count too: the stored text carries them (#15370).
    """
    return bool(content.strip()) and (extracted is None or extracted.has_usable_content)
