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
``fetch_content`` is here too: check the id, the type, download, read by type.
A provider answers how to ask (``_file_metadata``, ``_file_text``), where its
metadata keeps the date and link, and which readers it has (``_readers``).
"""

import asyncio
from typing import Any, Callable, Dict, List

from autobot_shared.auth import BearerAuth
from autobot_shared.secret_redaction import redact_content
from file_type_registry import file_types
from knowledge.connectors.base import AbstractConnector
from knowledge.connectors.content_extraction import extract_typed_text
from knowledge.connectors.models import ConnectorConfig, ContentResult, SourceInfo, SourceSkipped
from media.document.extraction import DocumentExtractionError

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
    #: Keys of a file's last-modified time and web link in the provider's metadata.
    _modified_key: str = ""
    _link_key: str = ""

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

    async def _skip_if_unavailable(self, file_name: str, file_id: str, extension: str) -> None:
        """Raise ``SourceSkipped`` when the file's type may not be read now (#23845)."""
        await file_types.refresh()
        reason = file_types.unavailable_reason(extension)
        if reason:
            raise SourceSkipped(f"{file_name} ({file_id}): {reason}")

    def _added_type_text(self, content_bytes: bytes, file_id: str, extension: str) -> str | None:
        """Text of an added type, or None (logged) when its reader failed or this process has none."""
        try:
            text = extract_typed_text(content_bytes, extension)
        except DocumentExtractionError:
            return None
        if text is None:
            self.logger.warning(
                "Unsupported file type for %s: %s (a type added by a plugin is read only by the API server)",
                file_id,
                extension,
            )
        return text

    def _indexable(self, text: str | None, file_name: str, file_id: str, link: str) -> str | None:
        """What to ingest for a file: None when reading it failed, "" when it has no text (ingest skips that)."""
        if text is None:
            self.logger.warning("Skipping %s (%s): no text could be extracted.", file_name, file_id)
            return None
        if not text.strip():
            # #13884: a skip nobody sees hid whole folders of scans. Empty is not a failure, but it is said.
            self.logger.warning("Nothing to index in %s (%s): it has no text.", file_name, file_id)
            return ""
        # redact_content is idempotent: the document readers have redacted already (#13708)
        return f"# {file_name}\n\nFile: {link}\n\n" + redact_content(text)

    async def fetch_content(self, source_id: str) -> ContentResult | None:
        """Fetch and extract the text of a drive file by ID; None when that failed (logged)."""
        file_id = self._file_id(source_id)
        if file_id is None:
            return None
        file_meta = await self._file_metadata(file_id)
        if file_meta is None:
            return None
        file_name = file_meta.get("name", "")
        extension = self._extension_of(file_meta)
        await self._skip_if_unavailable(file_name, file_id, extension)
        text = await self._file_text(file_meta, file_id, extension)
        if text is None:
            return None
        return await self._content_result(source_id, file_id, extension, file_meta, text)

    def _file_id(self, source_id: str) -> str | None:
        """The file ID of a "{connector_type}:{connector_id}:file:{file_id}" source_id."""
        parts = source_id.split(":")
        if len(parts) != 4 or parts[0] != self.connector_type or parts[2] != "file":
            self.logger.error("Invalid source_id format: %s", source_id)
            return None
        return parts[3]

    async def _answered(self, request: Callable, url: str, what: str, file_id: str, **kwargs) -> Dict | None:
        """The provider's answer to a GET, or None (logged) when it is not a 200."""
        answer = await request("GET", url, **kwargs)
        if answer.get("status_code") != 200:
            self.logger.error(
                "Failed to %s %s: HTTP %s",
                what % self.drive_label,
                file_id,
                answer.get("status_code"),
            )
            return None
        return answer

    async def _downloaded_text(
        self, request: Callable, url: str, file_meta: Dict, file_id: str, extension: str, **kwargs
    ) -> str | None:
        """Download a file and read it by its type; None when either failed."""
        answer = await self._answered(request, url, "download %s file", file_id, raw_content=True, **kwargs)
        if answer is None:
            return None
        file_name = file_meta.get("name", "")
        await self._skip_if_unavailable(file_name, file_id, extension)  # closed while downloading (#23845)
        content_bytes = answer.get("content", b"")
        return await asyncio.to_thread(self._read_by_type, content_bytes, file_meta, file_id, extension)

    def _read_by_type(self, content_bytes: bytes, file_meta: Dict, file_id: str, extension: str) -> str | None:
        """What to ingest of downloaded bytes, as ``_indexable`` gives it."""
        file_name = file_meta.get("name", "")
        reader = self._readers().get(extension)
        if extension == ".pdf" and reader:
            pdf = reader(content_bytes)
            if pdf is not None and not pdf.has_usable_text_layer:
                # #13884 finding 1: a page-number stamp or Bates number on every page is
                # not empty text, so the scan would reach the KB as an unsearchable document.
                self.logger.warning(
                    "Skipping %s (%s): no usable text layer — the document is scanned or image-only and needs OCR.",
                    file_name,
                    file_id,
                )
                return None
            text = pdf.text if pdf else None
        elif extension in (".md", ".txt"):
            text = self._utf8_text(content_bytes, "text file", file_id)
        elif reader:
            text = reader(content_bytes)
        else:
            text = self._added_type_text(content_bytes, file_id, extension)
        return self._indexable(text, file_name, file_id, file_meta.get(self._link_key, ""))

    def _utf8_text(self, content_bytes: bytes, what: str, file_id: str) -> str:
        """*content_bytes* as UTF-8, undecodable bytes replaced and said."""
        try:
            return content_bytes.decode("utf-8")
        except UnicodeDecodeError:
            self.logger.warning("Failed to decode %s %s as UTF-8", what, file_id)
            return content_bytes.decode("utf-8", errors="replace")

    async def _content_result(
        self, source_id: str, file_id: str, extension: str, file_meta: Dict, text: str
    ) -> ContentResult:
        """Record the file as seen and answer with its text and metadata."""
        last_modified = file_meta.get(self._modified_key, "")
        if last_modified:
            await self._store_ts(source_id, last_modified)
        metadata = {
            "file_id": file_id,
            "file_name": file_meta.get("name", ""),
            "file_extension": extension,
            "file_size": file_meta.get("size", 0),
            "last_modified": last_modified,
            "web_url": file_meta.get(self._link_key, ""),
            "connector_id": self.config.connector_id,
            **await self._provider_metadata(file_meta),
        }
        return ContentResult(source_id=source_id, content=text, content_type="text/plain", metadata=metadata)

    @staticmethod
    def _registry_media_type(extension: str, default: str) -> str:
        """The media type the file type registry has for *extension*, else *default*."""
        return file_types.media_type_of(extension) or default

    async def discover_sources(self) -> List[SourceInfo]:
        """Return a SourceInfo for every supported file in the configured drive/folder."""
        files = await self._list_all_files()
        sources: List[SourceInfo] = []
        for file_item in files:
            source_info = self._file_to_source_info(file_item)
            if source_info:
                sources.append(source_info)
        return sources
