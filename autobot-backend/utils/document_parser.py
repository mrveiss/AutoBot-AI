# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Universal Document Parser for Knowledge Base
Supports: PDF, DOC, DOCX, XLSX, PPT, PPTX, ODT, ODS, ODP, ODG
"""

import asyncio
from concurrent.futures import Executor
from pathlib import Path
from typing import Dict, Tuple

from autobot_shared.logging_manager import get_logger
from media.document.extraction import extract_docx, extract_pdf
from media.document.ingest_text import render_text_and_tables
from media.document.zip_formats import SUFFIX_BY_FORMAT, sniff_zip_format
from utils.file_types import DOCX_EXTENSIONS

logger = get_logger(__name__)

# Performance optimization: O(1) lookup for file extension checks (Issue #326)
POWERPOINT_EXTENSIONS = {".ppt", ".pptx"}
OPENDOCUMENT_GRAPHICS_EXTENSIONS = {".odp", ".odg"}


class DocumentParser:
    """Universal document parser for extracting text from various formats"""

    def __init__(self):
        """Initialize document parser"""
        self.supported_formats = {
            # PDF
            ".pdf": "application/pdf",
            # Microsoft Office
            ".doc": "application/msword",
            ".docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
            ".xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
            ".ppt": "application/vnd.ms-powerpoint",
            ".pptx": ("application/vnd.openxmlformats-officedocument.presentationml.presentation"),
            # OpenDocument
            ".odt": "application/vnd.oasis.opendocument.text",
            ".ods": "application/vnd.oasis.opendocument.spreadsheet",
            ".odp": "application/vnd.oasis.opendocument.presentation",
            ".odg": "application/vnd.oasis.opendocument.graphics",
        }

    async def extract_text(
        self, file_path: Path, mime_type: str | None = None, executor: Executor | None = None
    ) -> Tuple[str, Dict[str, any]]:
        """
        Extract text from document

        Args:
            file_path: Path to document file
            mime_type: Optional MIME type (will be inferred from extension if not provided)
            executor: Optional executor for the blocking parse (default: the loop's shared one). A caller that
                needs a bound on concurrent parses (chat attachments, #20195) passes its own.

        Returns:
            Tuple of (extracted_text, metadata_dict)
        """
        # Issue #358 - avoid blocking
        exists = await asyncio.to_thread(file_path.exists)
        if not exists:
            raise FileNotFoundError(f"Document not found: {file_path}")

        candidates = await asyncio.to_thread(self._candidate_extensions, file_path)

        if not candidates:
            raise ValueError(
                f"Unsupported document format: {file_path.suffix.lower()}. "
                f"Supported: {', '.join(self.supported_formats.keys())}"
            )

        # Run extraction in thread pool to avoid blocking
        text, metadata = await asyncio.get_running_loop().run_in_executor(
            executor, self._extract_text_sync, file_path, candidates
        )

        return text, metadata

    def _candidate_extensions(self, file_path: Path) -> list[str]:
        """Supported extensions to try, the content-verified one first (#16773).

        A renamed file used to be misrouted or rejected outright, because its name was
        the only input. When the archive's own members disagree with the name, the
        verified format leads and the name is still tried after it -- a mismatch alone
        never fails an extraction, mirroring how pdf/docx already behave.
        """
        extension = file_path.suffix.lower()
        verified = SUFFIX_BY_FORMAT.get(sniff_zip_format(file_path) or "")
        if verified and verified != extension:
            logger.info("%s: content says %s, name says %s — trying content first", file_path.name, verified, extension)
        return [c for c in dict.fromkeys([verified, extension]) if c in self.supported_formats]

    def _get_parser_for_extension(self, extension: str):
        """Get parser function for extension (Issue #315 - dispatch table)."""
        # Direct extension mapping for single-extension formats
        single_ext_parsers = {
            ".pdf": self._parse_pdf,
            ".xlsx": self._parse_xlsx,
            ".odt": self._parse_odt,
            ".ods": self._parse_ods,
            ".doc": self._parse_doc_fallback,
        }

        if extension in single_ext_parsers:
            return single_ext_parsers[extension]

        # Check extension sets for multi-extension formats (O(1) lookup)
        if extension in DOCX_EXTENSIONS:
            return self._parse_docx
        if extension in POWERPOINT_EXTENSIONS:
            return self._parse_pptx
        if extension in OPENDOCUMENT_GRAPHICS_EXTENSIONS:
            return self._parse_odp

        return None

    def _extract_text_sync(self, file_path: Path, candidates: list[str]) -> Tuple[str, Dict[str, any]]:
        """Synchronous text extraction (Issue #315 - refactored to dispatch table).

        #16773: *candidates* is the content-verified format first, then the file's own
        extension. Each is tried in turn, so a mislabeled document parses with the right
        parser instead of failing on the wrong one.
        """
        metadata = {
            "file_name": file_path.name,
            "file_size": file_path.stat().st_size,
            "format": candidates[0] if candidates else file_path.suffix.lower(),
        }

        last_error: Exception | None = None
        for extension in candidates:
            try:
                parser = self._get_parser_for_extension(extension)
                if parser is None:
                    raise ValueError(f"No parser implemented for {extension}")

                text = parser(file_path, metadata)
                metadata["format"] = extension
                metadata["extraction_success"] = True
                metadata["text_length"] = len(text)

                return text, metadata

            except Exception as e:
                last_error = e
                logger.warning("Parsing %s as %s failed: %s", file_path, extension, e)

        logger.error("Failed to parse %s, tried %s: %s", file_path, candidates, last_error, exc_info=True)
        metadata["extraction_success"] = False
        metadata["extraction_error"] = str(last_error)
        return "", metadata

    def _parse_pdf(self, file_path: Path, metadata: Dict) -> str:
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

    def _parse_docx(self, file_path: Path, metadata: Dict) -> str:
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

    def _parse_xlsx(self, file_path: Path, metadata: Dict) -> str:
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

    def _parse_pptx(self, file_path: Path, metadata: Dict) -> str:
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

    def _parse_odt(self, file_path: Path, metadata: Dict) -> str:
        """Extract text from ODT using odfpy"""
        from odf import text as odf_text
        from odf.opendocument import load

        doc = load(str(file_path))

        # Extract all text elements
        text_parts = []
        for element in doc.getElementsByType(odf_text.P):
            paragraph_text = self._extract_odf_text(element)
            if paragraph_text.strip():
                text_parts.append(paragraph_text)

        metadata["paragraph_count"] = len(text_parts)
        return "\n".join(text_parts)

    def _parse_ods(self, file_path: Path, metadata: Dict) -> str:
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
                row_values = [self._extract_odf_text(cell) for cell in cells]
                if any(val.strip() for val in row_values):
                    text_parts.append(" | ".join(row_values))

        return "\n".join(text_parts)

    def _parse_odp(self, file_path: Path, metadata: Dict) -> str:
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
                text = self._extract_odf_text(element)
                if text.strip():
                    text_parts.append(text)

        return "\n".join(text_parts)

    def _extract_odf_text(self, element) -> str:
        """Extract text from ODF element recursively"""
        text_parts = []

        # Get text content
        if hasattr(element, "data"):
            text_parts.append(str(element.data))

        # Recursively extract from child elements
        if hasattr(element, "childNodes"):
            for child in element.childNodes:
                child_text = self._extract_odf_text(child)
                if child_text:
                    text_parts.append(child_text)

        return "".join(text_parts)

    def _parse_doc_fallback(self, file_path: Path, metadata: Dict) -> str:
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


# Singleton instance
document_parser = DocumentParser()


def parse_document_text(file_path: Path) -> Tuple[str, Dict[str, any]]:
    """Parse *file_path* synchronously, for a caller already off the event loop (#16775).

    :meth:`DocumentParser.extract_text` is the async entry point and hands the work to a
    thread. The KB upload route is already inside ``asyncio.to_thread``, so it needs the
    same dispatch without a second thread hop or a nested loop -- and without a second
    copy of the parser table, which is how the two routes drifted apart before (#14333).

    Raises:
        ValueError: no supported format, by content or by name.
    """
    parser = DocumentParser()
    candidates = parser._candidate_extensions(file_path)
    if not candidates:
        raise ValueError(f"Unsupported document format: {file_path.suffix.lower()}")
    return parser._extract_text_sync(file_path, candidates)
