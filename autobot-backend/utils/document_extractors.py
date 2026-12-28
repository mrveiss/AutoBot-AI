# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Reusable Document Text Extraction Utilities

Provides async text extraction from various document formats:
- PDF files (pypdf)
- DOCX files (python-docx)
- Plain text files (TXT, MD, RST)
- Batch directory processing
- NumPy data type JSON encoding

This module is designed to be reusable by ANY component in the codebase,
not locked to the knowledge base.

Usage:
    from utils.document_extractors import DocumentExtractor

    # Extract from single file
    text = await DocumentExtractor.extract_from_pdf(Path("document.pdf"))

    # Extract from directory
    results = await DocumentExtractor.extract_from_directory(
        Path("docs/"),
        file_types=['.pdf', '.docx', '.md']
    )
"""

import asyncio
import json
from pathlib import Path
from typing import Dict, List

import aiofiles
import numpy as np

from autobot_shared.logging_manager import get_logger
from media.document.extraction import DocumentExtractionError, extract_docx, extract_pdf
from media.document.ingest_text import TABLE_SECTION_MARKER, render_tables, render_text_and_tables
from media.document.zip_formats import SUFFIX_BY_FORMAT, sniff_zip_format
from utils.file_categorization import HTML_EXTENSIONS
from utils.file_types import DOCX_EXTENSIONS

logger = get_logger(__name__)

# Formats DocumentExtractor delegates to DocumentParser (#14333). Legacy .doc goes there too: python-docx
# cannot read it, DocumentParser's fallback can when textract is installed (#19339).
_WIDE_FORMAT_SUFFIXES = {".xlsx", ".ppt", ".pptx", ".odt", ".ods", ".odp", ".odg", ".doc"}


# Issue #380: Module-level tuple for numpy numeric type checks
_NUMPY_NUMERIC_TYPES = (np.integer, np.floating)


class NumpyJSONEncoder(json.JSONEncoder):
    """
    Custom JSON encoder that handles NumPy data types

    Converts NumPy types to native Python types for JSON serialization:
    - np.integer → int
    - np.floating → float
    - np.ndarray → list
    - Objects with __float__ → float
    - Objects with __int__ → int

    Usage:
        data = {"array": np.array([1, 2, 3]), "value": np.float64(3.14)}
        json.dumps(data, cls=NumpyJSONEncoder)
    """

    def default(self, obj):
        """Convert NumPy types to JSON-serializable Python types."""
        if isinstance(obj, _NUMPY_NUMERIC_TYPES):  # Issue #380
            return obj.item()
        elif isinstance(obj, np.ndarray):
            return obj.tolist()
        elif hasattr(obj, "__float__"):
            return float(obj)
        elif hasattr(obj, "__int__"):
            return int(obj)
        return super().default(obj)


class DocumentExtractor:
    """
    Reusable document text extraction utility

    Provides static async methods for extracting text from various document formats.
    All methods are async to avoid blocking the event loop during I/O operations.
    """

    # Supported file types by category
    SUPPORTED_FORMATS = {
        "pdf": [".pdf"],
        "docx": sorted(DOCX_EXTENSIONS),  # legacy .doc is not docx (#19339)
        # #16785: .csv joins this group -- the GUI upload path (api/knowledge.py
        # _extract_file_content) treats it as plain text too, not a table format.
        "text": [".txt", ".md", ".rst", ".markdown", ".text", ".csv"],
        # #14333: spreadsheets, presentations and OpenDocument formats, parsed by
        # DocumentParser. Listed here so get_supported_extensions() and
        # is_supported_format() — which drive directory discovery — agree with
        # what extract_from_file() can actually handle. They disagreed before,
        # and a discovery pass that skips a format the extractor supports is a
        # silently smaller ingest, not an error anyone sees.
        "office": sorted(_WIDE_FORMAT_SUFFIXES),
        # #16785: same divergence as "office" above, for the two structured/markup
        # formats the GUI upload path (api/knowledge.py) already handles specially
        # rather than as plain text.
        "json": [".json"],
        "html": sorted(HTML_EXTENSIONS),  # extract_from_html sanitises any HTML
    }

    @staticmethod
    async def extract_from_pdf(file_path: str | Path) -> str:
        """
        Extract text from PDF file using pypdf

        Args:
            file_path: Path to PDF file

        Returns:
            Extracted text with pages separated by double newlines

        Raises:
            FileNotFoundError: If file doesn't exist
            ValueError: If file is not a valid PDF

        Example:
            text = await DocumentExtractor.extract_from_pdf("report.pdf")
        """
        file_path = Path(file_path)

        # Issue #358 - avoid blocking
        if not await asyncio.to_thread(file_path.exists):
            raise FileNotFoundError(f"PDF file not found: {file_path}")

        if file_path.suffix.lower() != ".pdf":
            raise ValueError(f"File is not a PDF: {file_path}")

        def extract_sync():
            """Synchronous PDF extraction wrapped for async execution.

            Delegates to the canonical extractor (#13893) rather than carrying a
            fourth copy of the pypdf loop; the ValueError contract is preserved
            for existing callers. Tables fold into the returned text via the
            shared renderer (#14970) — used to be dropped outright here.
            """
            try:
                return render_text_and_tables(extract_pdf(file_path.read_bytes()))
            except DocumentExtractionError as e:
                logger.error("Failed to read PDF %s: %s", file_path, e)
                raise ValueError(f"Invalid or corrupted PDF file: {file_path}") from e

        # Run sync operation in thread pool to avoid blocking
        return await asyncio.to_thread(extract_sync)

    @staticmethod
    async def extract_from_docx(file_path: str | Path) -> str:
        """
        Extract text from DOCX file using python-docx

        Args:
            file_path: Path to DOCX file

        Returns:
            Extracted text with paragraphs separated by double newlines

        Raises:
            FileNotFoundError: If file doesn't exist
            ValueError: If file is not a valid DOCX

        Example:
            text = await DocumentExtractor.extract_from_docx("document.docx")
        """
        file_path = Path(file_path)

        # Issue #358 - avoid blocking
        if not await asyncio.to_thread(file_path.exists):
            raise FileNotFoundError(f"DOCX file not found: {file_path}")

        if file_path.suffix.lower() not in DOCX_EXTENSIONS:  # O(1) lookup (Issue #326)
            raise ValueError(f"File is not a DOCX: {file_path}")

        def extract_sync():
            """Synchronous DOCX extraction wrapped for async execution.

            Delegates to the canonical extractor (#13893); the ValueError
            contract is preserved for existing callers, including the
            double-newline paragraph separation this function has always
            returned. Tables fold in via the shared renderer (#14970) — used
            to be dropped outright here, unlike the DOCX path in
            ``document_parser.py``.
            """
            try:
                extracted = extract_docx(file_path.read_bytes())
                paragraphs = [line for line in extracted.text.split("\n") if line.strip()]
                sections = ["\n\n".join(paragraphs)] if paragraphs else []
                table_text = render_tables(extracted.tables)
                if table_text:
                    sections += [TABLE_SECTION_MARKER, table_text]
                return "\n\n".join(sections)
            except DocumentExtractionError as e:
                logger.error("Failed to read DOCX %s: %s", file_path, e)
                raise ValueError(f"Invalid or corrupted DOCX file: {file_path}") from e

        # Run sync operation in thread pool to avoid blocking
        return await asyncio.to_thread(extract_sync)

    @staticmethod
    async def extract_from_text(file_path: str | Path, encoding: str = "utf-8") -> str:
        """
        Extract text from plain text file with proper UTF-8 encoding

        Args:
            file_path: Path to text file
            encoding: Text encoding (default: utf-8)

        Returns:
            File contents as string

        Raises:
            FileNotFoundError: If file doesn't exist
            UnicodeDecodeError: If encoding doesn't match file

        Example:
            text = await DocumentExtractor.extract_from_text("readme.md")
        """
        file_path = Path(file_path)

        # Issue #358 - avoid blocking
        if not await asyncio.to_thread(file_path.exists):
            raise FileNotFoundError(f"Text file not found: {file_path}")

        try:
            async with aiofiles.open(file_path, "r", encoding=encoding) as f:
                return await f.read()
        except UnicodeDecodeError as e:
            logger.error("Encoding error reading %s with %s: %s", file_path, encoding, e)
            raise
        except OSError as e:
            logger.error("Failed to read text file %s: %s", file_path, e)
            raise
        except Exception as e:
            logger.error("Unexpected error reading text file %s: %s", file_path, e)
            raise

    @staticmethod
    async def extract_from_file(file_path: str | Path) -> str:
        """
        Route to appropriate extraction method based on file extension

        Automatically detects file type and uses the correct extraction method.

        Supported formats:
        - .pdf: PDF documents
        - .docx: Microsoft Word documents (python-docx); legacy .doc via DocumentParser (needs textract)
        - .txt, .md, .rst, .markdown, .text, .csv: Plain text
        - .json: re-serialised with indent=2 (#16785)
        - .html: sanitised via api.knowledge._sanitize_html_content (#16785)
        - .xlsx, .ppt, .pptx, .odt, .ods, .odp, .odg, .doc: via DocumentParser

        Args:
            file_path: Path to file

        Returns:
            Extracted text

        Raises:
            ValueError: If file type is not supported
            FileNotFoundError: If file doesn't exist

        Example:
            # Automatically detects file type
            text = await DocumentExtractor.extract_from_file("document.pdf")
            text = await DocumentExtractor.extract_from_file("notes.md")
        """
        file_path = Path(file_path)
        suffix = file_path.suffix.lower()

        # #16773: a ZIP-based document's own members outrank a wrong name. Only the route
        # changes here; each parser still reads the file itself.
        verified = SUFFIX_BY_FORMAT.get(await asyncio.to_thread(sniff_zip_format, file_path) or "")
        if verified and verified != suffix:
            logger.info("Routing %s as %s: its content disagrees with its name", file_path.name, verified)
            suffix = verified

        # Route based on file extension
        if suffix in DocumentExtractor.SUPPORTED_FORMATS["pdf"]:
            return await DocumentExtractor.extract_from_pdf(file_path)
        elif suffix in DocumentExtractor.SUPPORTED_FORMATS["docx"]:
            return await DocumentExtractor.extract_from_docx(file_path)
        elif suffix in DocumentExtractor.SUPPORTED_FORMATS["text"]:
            return await DocumentExtractor.extract_from_text(file_path)
        elif suffix in _WIDE_FORMAT_SUFFIXES:
            # #14333: spreadsheets, presentations and OpenDocument formats are
            # handled by DocumentParser, which owns those parsers. Delegating
            # rather than reimplementing keeps one extraction path per format —
            # both routes bottom out in media/document/extraction.py for PDF and
            # DOCX, so nothing is forked here.
            return await DocumentExtractor.extract_from_office(file_path)
        elif suffix in DocumentExtractor.SUPPORTED_FORMATS["json"]:
            return await DocumentExtractor.extract_from_json(file_path)
        elif suffix in DocumentExtractor.SUPPORTED_FORMATS["html"]:
            return await DocumentExtractor.extract_from_html(file_path)
        else:
            raise ValueError(
                f"Unsupported file type: {suffix}. "
                f"Supported formats: {DocumentExtractor.get_supported_extensions()}"
            )

    @staticmethod
    async def extract_from_office(file_path: str | Path) -> str:
        """Extract text from a spreadsheet, presentation or OpenDocument file.

        Thin delegation to :class:`~utils.document_parser.DocumentParser`, which
        carries the parsers for these formats. Imported at call time so a caller
        that never touches them does not pay for odfpy/openpyxl/python-pptx.
        """
        from utils.document_parser import document_parser

        file_path = Path(file_path)
        if not await asyncio.to_thread(file_path.exists):
            raise FileNotFoundError(f"File not found: {file_path}")

        text, metadata = await document_parser.extract_text(file_path)
        if not metadata.get("extraction_success", False):
            raise ValueError(f"Failed to parse {file_path.name}: {metadata.get('extraction_error', 'unknown error')}")
        if not text and metadata.get("warning"):  # e.g. .doc without textract: an error, never an empty ingest
            raise ValueError(f"Cannot parse {file_path.name}: {metadata['warning']}")
        return text

    @staticmethod
    async def extract_from_json(file_path: str | Path) -> str:
        """Extract text from a JSON file, matching the GUI upload path exactly (#16785).

        Valid JSON is re-serialised with indent=2 so its structure survives
        embedding; invalid-but-decodable JSON falls back to the raw text. Bytes
        that are not valid UTF-8 raise UnicodeDecodeError rather than being
        replaced -- api/knowledge.py's upload path has the same behavior, since
        its fallback decode only runs after a JSONDecodeError, not a
        UnicodeDecodeError.
        """
        file_path = Path(file_path)
        if not await asyncio.to_thread(file_path.exists):
            raise FileNotFoundError(f"JSON file not found: {file_path}")

        async with aiofiles.open(file_path, "rb") as f:
            raw = await f.read()
        try:
            return json.dumps(json.loads(raw.decode("utf-8")), indent=2)
        except json.JSONDecodeError:
            return raw.decode("utf-8", errors="replace")

    @staticmethod
    async def extract_from_html(file_path: str | Path) -> str:
        """Extract text from an HTML file via the GUI upload path's sanitiser (#16785).

        Reuses api.knowledge._sanitize_html_content rather than a second
        sanitiser. Imported at call time: this module is reusable by any
        component, and api.knowledge (a FastAPI router module) is not a
        dependency a plain-text extraction should carry for callers who never
        touch HTML.
        """
        from api.knowledge import _sanitize_html_content

        file_path = Path(file_path)
        if not await asyncio.to_thread(file_path.exists):
            raise FileNotFoundError(f"HTML file not found: {file_path}")

        async with aiofiles.open(file_path, "rb") as f:
            raw = await f.read()
        content, _title = _sanitize_html_content(raw.decode("utf-8", errors="replace"))
        return content

    @staticmethod
    async def _validate_directory(directory_path: Path) -> None:
        """Validate directory exists and is a directory (Issue #281 - extracted helper)."""
        if not await asyncio.to_thread(directory_path.exists):
            raise FileNotFoundError(f"Directory not found: {directory_path}")
        if not await asyncio.to_thread(directory_path.is_dir):
            raise NotADirectoryError(f"Path is not a directory: {directory_path}")

    @staticmethod
    def _collect_files_sync(
        directory_path: Path,
        file_types: List[str],
        glob_pattern: str,
        max_files: int | None,
    ) -> List[Path]:
        """Sync helper for collecting files (Issue #281 - extracted helper)."""
        result_files = []
        for ft in file_types:
            if not ft.startswith("."):
                ft = f".{ft}"

            for fp in directory_path.glob(f"{glob_pattern}{ft}"):
                if fp.is_file():
                    result_files.append(fp)
                    if max_files and len(result_files) >= max_files:
                        break

            if max_files and len(result_files) >= max_files:
                break
        return result_files

    @staticmethod
    async def _extract_single_file(file_path: Path) -> tuple:
        """Extract text from single file with error handling (Issue #281 - extracted helper)."""
        try:
            text = await DocumentExtractor.extract_from_file(file_path)
            logger.info("✅ Extracted %s chars from %s", len(text), file_path.name)
            return (file_path, text)
        except Exception as e:
            logger.error("❌ Failed to extract from %s: %s", file_path, e)
            return (file_path, None)

    @staticmethod
    async def extract_from_directory(
        directory_path: str | Path,
        file_types: List[str] | None = None,
        recursive: bool = True,
        max_files: int | None = None,
    ) -> Dict[Path, str]:
        """
        Extract text from all supported documents in a directory.

        Issue #281: Refactored from 110 lines to use extracted helper methods.

        Args:
            directory_path: Path to directory to process
            file_types: List of file extensions to process (default: all supported)
            recursive: Process subdirectories recursively (default: True)
            max_files: Maximum number of files to process (default: unlimited)

        Returns:
            Dict mapping file paths to extracted text

        Raises:
            FileNotFoundError: If directory doesn't exist
            NotADirectoryError: If path is not a directory
        """
        directory_path = Path(directory_path)
        await DocumentExtractor._validate_directory(directory_path)

        if file_types is None:
            file_types = DocumentExtractor.get_supported_extensions()

        glob_pattern = "**/*" if recursive else "*"
        all_files = await asyncio.to_thread(
            DocumentExtractor._collect_files_sync,
            directory_path,
            file_types,
            glob_pattern,
            max_files,
        )

        logger.info("Found %s files to process in %s", len(all_files), directory_path)

        # Process all files concurrently
        tasks = [DocumentExtractor._extract_single_file(fp) for fp in all_files]
        results = await asyncio.gather(*tasks)

        # Build result dict (exclude failures)
        extracted_texts = {fp: text for fp, text in results if text is not None}

        logger.info(f"Successfully extracted {len(extracted_texts)}/{len(all_files)} files " f"from {directory_path}")

        return extracted_texts

    @staticmethod
    def get_supported_extensions() -> List[str]:
        """
        Get list of all supported file extensions

        Returns:
            List of file extensions (e.g., ['.pdf', '.docx', '.txt'])

        Example:
            extensions = DocumentExtractor.get_supported_extensions()
            # ['.pdf', '.docx', '.doc', '.txt', '.md', '.rst', '.markdown', '.text']
        """
        all_extensions = []
        for extensions in DocumentExtractor.SUPPORTED_FORMATS.values():
            all_extensions.extend(extensions)
        return all_extensions

    @staticmethod
    def is_supported_format(file_path: str | Path) -> bool:
        """
        Check if file format is supported

        Args:
            file_path: Path to file

        Returns:
            True if file format is supported, False otherwise

        Example:
            if DocumentExtractor.is_supported_format("report.pdf"):
                text = await DocumentExtractor.extract_from_file("report.pdf")
        """
        suffix = Path(file_path).suffix.lower()
        return suffix in DocumentExtractor.get_supported_extensions()


# Convenience functions for backward compatibility
async def extract_pdf_text(file_path: str | Path) -> str:
    """Convenience function for PDF extraction"""
    return await DocumentExtractor.extract_from_pdf(file_path)


async def extract_docx_text(file_path: str | Path) -> str:
    """Convenience function for DOCX extraction"""
    return await DocumentExtractor.extract_from_docx(file_path)


async def extract_text_file(file_path: str | Path) -> str:
    """Convenience function for text file extraction"""
    return await DocumentExtractor.extract_from_text(file_path)
