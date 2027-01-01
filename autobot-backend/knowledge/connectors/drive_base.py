# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Shared core of the file-drive connectors (Issue #18557, slice 3; parent #17312).

``gdrive.py`` and ``onedrive.py`` carried identical ``discover_sources``,
``auth_schema`` and ``max_concurrency``, near-identical ``output_schema`` and the
same common config parsing.  Change detection already lives in
``AbstractConnector._detect_changes_via_file_listing()`` (#12659); this class
adds the rest.  Provider hooks: ``drive_label`` (schema descriptions),
``_extra_output_properties`` (provider-only metadata fields),
``_default_extensions`` and ``_file_to_source_info`` / ``_list_all_files``.
``fetch_content`` stays per provider (only ~0.6 similar); the steps both take are here.
"""

from typing import Any, Dict, List

from autobot_shared.auth import BearerAuth
from autobot_shared.secret_redaction import redact_content
from knowledge.connectors.base import AbstractConnector
from knowledge.connectors.models import ConnectorConfig, SourceInfo
from media.document.extraction import ExtractedDocument

_DEFAULT_MAX_CONCURRENCY = 4
_DEFAULT_MAX_FILE_SIZE_MB = 100


class DriveConnector(AbstractConnector):
    """Bearer-token file-drive connector base (Google Drive, OneDrive)."""

    #: Provider name used in schema descriptions, e.g. ``"OneDrive"``.
    drive_label: str = ""
    #: Extensions indexed when the config does not set ``supported_extensions``.
    _default_extensions: List[str] = []
    #: Provider-only ``ContentResult.metadata`` schema properties (appended last).
    _extra_output_properties: Dict[str, Any] = {}

    @classmethod
    def auth_schema(cls) -> type:
        """Drive providers require a bearer token (OAuth2 access token)."""
        return BearerAuth

    @classmethod
    def output_schema(cls) -> Dict[str, Any]:
        """Return JSONSchema for ContentResult.metadata."""
        properties: Dict[str, Any] = {
            "file_id": {"type": "string", "description": "%s file ID" % cls.drive_label},
            "file_name": {"type": "string", "description": "File name with extension"},
            "file_extension": {"type": "string", "description": "File extension (e.g., .docx)"},
            "file_path": {"type": "string", "description": "Full path in drive"},
            "file_size": {"type": "integer", "description": "File size in bytes"},
            "last_modified": {"type": "string", "description": "ISO-8601 last modified datetime"},
            "web_url": {"type": "string", "description": "Web URL to view file"},
            "drive_id": {"type": "string", "description": "Drive ID"},
        }
        properties.update(cls._extra_output_properties)
        return {
            "type": "object",
            "required": ["file_id", "file_name", "file_extension", "last_modified"],
            "properties": properties,
        }

    @property
    def max_concurrency(self) -> int:
        """Max parallel file fetches. Default 4."""
        cfg_val = self.config.max_concurrency
        return cfg_val if cfg_val is not None else _DEFAULT_MAX_CONCURRENCY

    def __init__(self, config: ConnectorConfig) -> None:
        super().__init__(config)
        cfg = config.config
        self._token: str = cfg.get("token", "")
        self._drive_id = cfg.get("drive_id")
        self._sync_subfolders: bool = cfg.get("sync_subfolders", True)
        self._max_file_size: int = cfg.get("max_file_size_mb", _DEFAULT_MAX_FILE_SIZE_MB) * 1024 * 1024
        self._supported_extensions: List[str] = cfg.get("supported_extensions", self._default_extensions)

    async def discover_sources(self) -> List[SourceInfo]:
        """Return a SourceInfo for every supported file in the configured drive/folder."""
        files = await self._list_all_files()
        sources: List[SourceInfo] = []
        for file_item in files:
            source_info = self._file_to_source_info(file_item)
            if source_info:
                sources.append(source_info)
        return sources

    def _file_id_of(self, source_id: str) -> str | None:
        """The file ID in ``<connector_type>:{connector_id}:file:{file_id}``; None for any other form."""
        parts = source_id.split(":")
        if len(parts) != 4 or parts[0] != self.connector_type or parts[2] != "file":
            self.logger.error("Invalid source_id format: %s", source_id)
            return None
        return parts[3]

    def _decoded(self, content_bytes: bytes, what: str) -> str:
        """The bytes as UTF-8 text; a part that is not UTF-8 is replaced, and the log says so."""
        try:
            return content_bytes.decode("utf-8")
        except UnicodeDecodeError:
            self.logger.warning("Failed to decode %s as UTF-8", what)
            return content_bytes.decode("utf-8", errors="replace")

    def _usable_pdf_text(self, extracted: ExtractedDocument | None, file_name: str, file_id: str) -> str | None:
        """The text of a PDF, empty when it could not be parsed; None for a scan without a usable text layer."""
        if extracted is None:
            return ""
        if not extracted.has_usable_text_layer:
            # #13884 finding 1: a page-number stamp or Bates number on every
            # page passes the ``not text.strip()`` check of _with_header, so the
            # scan would otherwise reach the KB as an unsearchable document.
            self.logger.warning(
                "Skipping %s (%s): no usable text layer — the document is scanned or image-only and needs OCR.",
                file_name,
                file_id,
            )
            return None
        return extracted.text

    def _with_header(self, text: str, file_name: str, file_id: str, web_url: str) -> str | None:
        """The redacted text under a header that names its file; None when there is no text."""
        if not text.strip():
            # #13884: this was logger.debug, so a sync over a folder of scanned
            # PDFs skipped every file and reported nothing at all. The skip is
            # correct; its invisibility was not. Kept format-agnostic here —
            # OCR is only the fix for a scan, not for a blank .md (#13884).
            self.logger.warning("Skipping %s (%s): no text could be extracted.", file_name, file_id)
            return None
        # redact_content is idempotent -- extract_text_from_docx already redacts its branch (#13708)
        return f"# {file_name}\n\nFile: {web_url}\n\n" + redact_content(text)
