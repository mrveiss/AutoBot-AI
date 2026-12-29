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

from autobot_shared.file_types_contract import FileType
from autobot_shared.logging_manager import get_logger
from file_type_registry import file_types
from media.document.extraction import DocumentExtractionError
from media.document.ingest_text import render_text_and_tables
from media.document.zip_formats import SUFFIX_BY_FORMAT, sniff_zip_format
from utils.text_decoding import sanitize_html_content

logger = get_logger(__name__)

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

    @staticmethod
    async def extract_from_pdf(file_path: str | Path) -> str:
        """Text of a PDF, pages marked and tables folded in (#14970).

        Raises:
            FileNotFoundError: If file doesn't exist
            ValueError: If file is not a PDF, cannot be parsed, or PDF files may not be read
        """
        return await DocumentExtractor._extract_named(Path(file_path), "pdf")

    @staticmethod
    async def extract_from_docx(file_path: str | Path) -> str:
        """Text of a .docx, paragraphs a blank line apart and tables folded in (#14970).

        Raises:
            FileNotFoundError: If file doesn't exist
            ValueError: If file is not a DOCX, cannot be parsed, or DOCX files may not be read
        """
        return await DocumentExtractor._extract_named(Path(file_path), "docx")

    @staticmethod
    async def _extract_named(file_path: Path, name: str) -> str:
        """Read *file_path* as the type *name*, refusing a file of another extension."""
        # Issue #358 - avoid blocking
        if not await asyncio.to_thread(file_path.exists):
            raise FileNotFoundError(f"{name.upper()} file not found: {file_path}")

        await file_types.refresh()
        file_type = file_types.require_named(name)
        if file_path.suffix.lower() not in file_type.extensions:
            raise ValueError(f"File is not a {name.upper()}: {file_path}")
        return await DocumentExtractor._extract_read(file_path, file_type)

    @staticmethod
    async def _extract_read(file_path: Path, file_type: FileType) -> str:
        """The type's reader, then its layout; the ValueError contract is the one callers have always had."""
        label = file_type.name.upper()

        def extract_sync():
            write_out = file_type.layout or render_text_and_tables
            try:
                return write_out(file_type.read(file_path.read_bytes(), file_path.name))
            except DocumentExtractionError as e:
                logger.error("Failed to read %s %s: %s", label, file_path, e)
                raise ValueError(f"Invalid or corrupted {label} file: {file_path}") from e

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
        - .html: sanitised via utils.text_decoding (#16785)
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
        await file_types.refresh()

        # #16773: a ZIP-based document's own members outrank a wrong name. Only the route
        # changes here; each parser still reads the file itself.
        verified = SUFFIX_BY_FORMAT.get(await asyncio.to_thread(sniff_zip_format, file_path) or "")
        if verified and verified != suffix:
            logger.info("Routing %s as %s: its content disagrees with its name", file_path.name, verified)
            suffix = verified

        # Route by the category of the type that claims the extension (#23845)
        if file_types.claimed(suffix) is None:
            raise ValueError(
                f"Unsupported file type: {suffix}. "
                f"Supported formats: {DocumentExtractor.get_supported_extensions()}"
            )
        file_type = file_types.require(suffix)  # FileTypeUnavailable is a ValueError
        by_category = {
            "text": DocumentExtractor.extract_from_text,
            "data": DocumentExtractor.extract_from_json,
            "markup": DocumentExtractor.extract_from_html,
        }
        if file_type.category in by_category:
            return await by_category[file_type.category](file_path)
        if file_type.parse and not file_type.layout:
            # #14333: these are read through DocumentParser, one extraction path per format.
            return await DocumentExtractor.extract_from_office(file_path)
        return await DocumentExtractor._extract_read(file_path, file_type)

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

        The same sanitiser as the upload path, not a second one.
        """
        file_path = Path(file_path)
        if not await asyncio.to_thread(file_path.exists):
            raise FileNotFoundError(f"HTML file not found: {file_path}")

        async with aiofiles.open(file_path, "rb") as f:
            raw = await f.read()
        content, _title = sanitize_html_content(raw.decode("utf-8", errors="replace"))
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
            Sorted extensions of the file types that can be read now (#23845)

        Example:
            extensions = DocumentExtractor.get_supported_extensions()
        """
        return sorted(extension for file_type in file_types.types() for extension in file_type.extensions)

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
