# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Universal Document Parser for Knowledge Base

Which formats it reads, and with what, comes from the file type registry (#23845).
"""

import asyncio
from concurrent.futures import Executor
from functools import partial
from pathlib import Path
from typing import Dict, Tuple

from autobot_shared.file_types_contract import FileType
from autobot_shared.logging_manager import get_logger
from file_type_registry import FileTypeUnavailable, file_types
from media.document.ingest_text import render_text_and_tables
from media.document.zip_formats import SUFFIX_BY_FORMAT, sniff_zip_format

logger = get_logger(__name__)


def _parse_by_reading(file_type: FileType, file_path: Path, metadata: Dict) -> str:
    """For a type with no parser of its own: read the bytes and write the result out."""
    return render_text_and_tables(file_type.read(file_path.read_bytes(), file_path.name))


class DocumentParser:
    """Universal document parser for extracting text from various formats"""

    @property
    def supported_formats(self) -> Dict[str, str]:
        """``{extension: media type}`` of the document types; a disabled one is listed and refused with why."""
        return file_types.document_media_types()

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

        await file_types.refresh()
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
        """The parser of the type that claims *extension*; None when nothing does (#23845).

        Raises ``FileTypeUnavailable`` for a claimed type that may not be read, so the reason reaches the caller.
        """
        if file_types.claimed(extension) is None:
            return None
        file_type = file_types.require(extension)
        return file_type.parse or partial(_parse_by_reading, file_type)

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

            except FileTypeUnavailable as e:  # what may not be read is not tried as another type either
                last_error = e
                break
            except Exception as e:
                last_error = e
                logger.warning("Parsing %s as %s failed: %s", file_path, extension, e)

        logger.error("Failed to parse %s, tried %s: %s", file_path, candidates, last_error, exc_info=True)
        metadata["extraction_success"] = False
        metadata["extraction_error"] = str(last_error)
        return "", metadata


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
