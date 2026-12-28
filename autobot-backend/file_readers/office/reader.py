# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Spreadsheet, presentation, OpenDocument and legacy Word readers (#23845).

``read`` takes bytes and goes through the document parser by way of a temporary file; ``parse`` reads a file
already on disk and is what that parser calls back.
"""

from __future__ import annotations

import importlib.util
import tempfile
from functools import partial
from pathlib import Path
from typing import Dict

from autobot_shared.file_types_contract import FileType
from autobot_shared.logging_manager import get_logger
from media.document.extraction import DocumentDependencyError, DocumentExtractionError, ExtractedDocument
from media.document.zip_formats import SUFFIX_BY_FORMAT

logger = get_logger(__name__)


# : The third-party module each office format's parser imports. Checked before : delegating so a missing library stays
# a DEPENDENCY error: the shared sync : parser catches every exception per candidate and reports one "extraction :
# failed" string, which would otherwise report a deployment gap as a bad : document -- the exact conflation the
# pipeline's two error paths exist to : prevent (#13895, and the comment on DocumentDependencyError above).
_OFFICE_PARSER_MODULE = {
    "xlsx": "openpyxl",
    "pptx": "pptx",
    "odt": "odf",
    "ods": "odf",
    "odp": "odf",
    "odg": "odf",
}


def extract_office(raw: bytes, detected: str) -> ExtractedDocument:
    """Extract a spreadsheet, presentation or OpenDocument file (#16784).

    These formats used to fall through to :func:`extract_plain_text`, which
    decoded their ZIP bytes as if they were text. The result was binary noise
    presented as document text, flowing onward into the knowledge base and into
    prompts through retrieval. Silent garbage is worse than a refusal: nothing
    downstream could tell a bad document from one this path could not read.

    ``utils.document_parser`` already owns working parsers for all six, so this
    delegates rather than forking a second implementation. It raises on failure
    instead of returning empty text, so the caller's existing error handling
    names the format rather than reporting success with nothing in it.
    """
    # Local import, deliberately: utils.document_parser imports FROM this
    # module, so a module-level import here is a cycle. Deferred to call time,
    # when both modules are fully loaded.
    from utils.document_parser import parse_document_text

    module = _OFFICE_PARSER_MODULE[detected]
    if importlib.util.find_spec(module) is None:
        raise DocumentDependencyError(f"{module} is required to extract {detected} documents")

    with tempfile.NamedTemporaryFile(suffix=SUFFIX_BY_FORMAT[detected], delete=False) as handle:
        handle.write(raw)
        path = Path(handle.name)
    try:
        text, metadata = parse_document_text(path)
    except ValueError as exc:
        raise DocumentExtractionError(f"cannot extract {detected}: {exc}") from exc
    finally:
        path.unlink(missing_ok=True)

    if not metadata.get("extraction_success"):
        reason = metadata.get("extraction_error", "no parser succeeded")
        raise DocumentExtractionError(f"cannot extract {detected}: {reason}")

    # tables_attempted stays False on purpose (#13895): these parsers fold sheet and table content into the text
    # rather than populating `tables`, so claiming tables were attempted would make an empty `tables` mean "none
    # found" when it means "not collected separately".
    return ExtractedDocument(format=detected, text=text)


def parse_xlsx(file_path: Path, metadata: Dict) -> str:
    """Extract text from Excel using openpyxl"""
    from openpyxl import load_workbook

    wb = load_workbook(str(file_path), data_only=True)
    metadata["sheet_count"] = len(wb.sheetnames)

    text_parts = []
    for sheet_name in wb.sheetnames:
        sheet = wb[sheet_name]
        text_parts.append(f"--- Sheet: {sheet_name} ---")

        for row in sheet.iter_rows(values_only=True):
            # Filter out empty rows
            row_values = [str(cell) if cell is not None else "" for cell in row]
            if any(val.strip() for val in row_values):
                text_parts.append(" | ".join(row_values))

    return "\n".join(text_parts)


def parse_pptx(file_path: Path, metadata: Dict) -> str:
    """Extract text from PowerPoint using python-pptx"""
    from pptx import Presentation

    prs = Presentation(str(file_path))
    metadata["slide_count"] = len(prs.slides)

    text_parts = []
    for slide_num, slide in enumerate(prs.slides, 1):
        text_parts.append(f"--- Slide {slide_num} ---")

        # Extract text from shapes
        for shape in slide.shapes:
            if hasattr(shape, "text") and shape.text.strip():
                text_parts.append(shape.text)

        # Extract speaker notes if present
        if slide.has_notes_slide:
            notes_text = slide.notes_slide.notes_text_frame.text
            if notes_text.strip():
                text_parts.append(f"[Speaker Notes: {notes_text}]")

    return "\n".join(text_parts)


def parse_odt(file_path: Path, metadata: Dict) -> str:
    """Extract text from ODT using odfpy"""
    from odf import text as odf_text
    from odf.opendocument import load

    doc = load(str(file_path))

    # Extract all text elements
    text_parts = []
    for element in doc.getElementsByType(odf_text.P):
        paragraph_text = _extract_odf_text(element)
        if paragraph_text.strip():
            text_parts.append(paragraph_text)

    metadata["paragraph_count"] = len(text_parts)
    return "\n".join(text_parts)


def parse_ods(file_path: Path, metadata: Dict) -> str:
    """Extract text from ODS using odfpy"""
    from odf.opendocument import load
    from odf.table import Table, TableCell, TableRow

    doc = load(str(file_path))

    text_parts = []
    tables = doc.getElementsByType(Table)
    metadata["table_count"] = len(tables)

    for table in tables:
        table_name = table.getAttribute("name")
        text_parts.append(f"--- Table: {table_name} ---")

        for row in table.getElementsByType(TableRow):
            cells = row.getElementsByType(TableCell)
            row_values = [_extract_odf_text(cell) for cell in cells]
            if any(val.strip() for val in row_values):
                text_parts.append(" | ".join(row_values))

    return "\n".join(text_parts)


def parse_odp(file_path: Path, metadata: Dict) -> str:
    """Extract text from ODP/ODG using odfpy"""
    from odf import text as odf_text
    from odf.draw import Page
    from odf.opendocument import load

    doc = load(str(file_path))

    text_parts = []
    pages = doc.getElementsByType(Page)
    metadata["page_count"] = len(pages)

    for page_num, page in enumerate(pages, 1):
        text_parts.append(f"--- Page {page_num} ---")

        # Extract all text from page
        for element in page.getElementsByType(odf_text.P):
            text = _extract_odf_text(element)
            if text.strip():
                text_parts.append(text)

    return "\n".join(text_parts)


def _extract_odf_text(element) -> str:
    """Extract text from ODF element recursively"""
    text_parts = []

    # Get text content
    if hasattr(element, "data"):
        text_parts.append(str(element.data))

    # Recursively extract from child elements
    if hasattr(element, "childNodes"):
        for child in element.childNodes:
            child_text = _extract_odf_text(child)
            if child_text:
                text_parts.append(child_text)

    return "".join(text_parts)


def parse_doc(file_path: Path, metadata: Dict) -> str:
    """
    Fallback parser for old .doc format

    Note: Requires textract or antiword to be installed.
    If not available, returns empty string with warning.
    """
    try:
        import textract

        text = textract.process(str(file_path)).decode("utf-8")
        return text
    except ImportError:
        logger.warning("textract not installed - cannot parse .doc files. " "Install with: pip install textract")
        metadata["warning"] = "textract required for .doc files"
        return ""
    except Exception as e:
        logger.error("Failed to parse .doc file: %s", e)
        metadata["warning"] = f".doc parse failed: {e}"  # the caller rejects it, never an empty ingest
        return ""


def read_legacy_word(raw: bytes, filename: str) -> ExtractedDocument:
    """A .doc from bytes: an error when nothing could read it, never an empty document."""
    metadata: Dict = {}
    with tempfile.NamedTemporaryFile(suffix=".doc") as handle:
        handle.write(raw)
        handle.flush()
        text = parse_doc(Path(handle.name), metadata)
    if not text and metadata.get("warning"):
        raise DocumentExtractionError(f"cannot extract doc: {metadata['warning']}")
    return ExtractedDocument(format="doc", text=text)


def _read_archive(detected: str, raw: bytes, filename: str) -> ExtractedDocument:
    return extract_office(raw, detected)


def _office_type(name: str, category: str, media_types: tuple, parse, extensions=(), upload=True) -> FileType:
    own = f".{name}"
    return FileType(
        name=name,
        extensions=(own, *extensions),
        media_types=media_types,
        category=category,
        read=partial(_read_archive, name),
        parse=parse,
        upload_extensions=(own,) if upload else (),
    )


_OOXML = "application/vnd.openxmlformats-officedocument."
_ODF = "application/vnd.oasis.opendocument."

FILE_TYPES = (
    FileType(
        name="doc",
        extensions=(".doc",),
        media_types=("application/msword",),
        category="document",
        read=read_legacy_word,
        parse=parse_doc,
    ),
    _office_type("xlsx", "spreadsheet", (_OOXML + "spreadsheetml.sheet",), parse_xlsx),
    _office_type(
        "pptx",
        "presentation",
        (_OOXML + "presentationml.presentation", "application/vnd.ms-powerpoint"),
        parse_pptx,
        extensions=(".ppt",),
    ),
    _office_type("odt", "document", (_ODF + "text",), parse_odt),
    _office_type("ods", "spreadsheet", (_ODF + "spreadsheet",), parse_ods),
    _office_type("odp", "presentation", (_ODF + "presentation",), parse_odp),
    _office_type("odg", "drawing", (_ODF + "graphics",), parse_odp, upload=False),
)
