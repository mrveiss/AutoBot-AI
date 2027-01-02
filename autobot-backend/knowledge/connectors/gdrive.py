# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Google Drive Knowledge Connector (Issue #9003)

Indexes documents from Google Drive personal and shared drives into the
AutoBot knowledge base via Google Drive API v3.

Supported file types:
- Google Docs (.gdoc) - exported as plain text
- Google Sheets (.gsheet) - exported as CSV then text
- PDF documents (.pdf) - text extraction
- Word documents (.docx) - full text extraction
- Markdown files (.md) - raw content

Config keys (under ``ConnectorConfig.config``):
    token (str): Google Drive API OAuth2 access token. Required.
    source_type (str): "mydrive" or "shared". Default "mydrive".
    drive_id (str): Specific shared drive ID. Required when source_type is "shared".
    folder_id (str): Specific folder ID to sync. Default None (root).
    sync_subfolders (bool): Recursively sync subfolders. Default True.
    max_file_size_mb (int): Skip files larger than this. Default 100MB.
    supported_extensions (list[str]): File extensions to index.
                                      Default [".gdoc", ".gsheet", ".pdf", ".docx", ".md"].
"""

import asyncio
from datetime import datetime
from typing import Any, Dict, List, Optional

import aiohttp

from autobot_shared.http_client import get_http_client
from autobot_shared.logging_manager import get_logger
from autobot_shared.time_utils import now_utc, parse_utc_iso
from knowledge.connectors.base import VENDOR_API_EGRESS
from knowledge.connectors.content_extraction import extract_pdf_document as _extract_pdf_document
from knowledge.connectors.content_extraction import extract_text_from_docx as _extract_text_from_docx
from knowledge.connectors.drive_base import DriveConnector
from knowledge.connectors.listing import list_by_cursor, record_of
from knowledge.connectors.models import (
    ChangeInfo,
    ConnectorConfig,
    ContentResult,
    SourceInfo,
)
from knowledge.connectors.registry import ConnectorRegistry

logger = get_logger(__name__)

_DRIVE_API_BASE = "https://www.googleapis.com/drive/v3"

# Default supported extensions (Google native + common formats)
_DEFAULT_EXTENSIONS = [".gdoc", ".gsheet", ".pdf", ".docx", ".md", ".txt"]

# Max file size in bytes (default 100MB)
_DEFAULT_MAX_FILE_SIZE = 100 * 1024 * 1024

# Google Drive native MIME types
_GDOC_MIME = "application/vnd.google-apps.document"
_GSHEET_MIME = "application/vnd.google-apps.spreadsheet"
_FOLDER_MIME = "application/vnd.google-apps.folder"

# What a listing asks for of each file
_FILE_FIELDS = "id,name,mimeType,size,modifiedTime,webViewLink,parents,driveId"

# Issue #12659: _load_ts()/_store_ts()/_classify_change() moved to
# AbstractConnector (byte-identical to onedrive.py's copies). This connector's
# Redis prefix and _modified_time_field both match the base class defaults
# ("connector:gdrive:ts:" derived from connector_type, and "modifiedTime"), so no override is needed.


@ConnectorRegistry.register("gdrive")
class GoogleDriveConnector(DriveConnector):
    """Knowledge connector for Google Drive personal and shared drives.

    Indexes documents from Google Drive into the AutoBot knowledge base.
    Supports incremental sync via last-modified timestamp comparison.

    Each file becomes one KB fact keyed by ``gdrive:{connector_id}:file:{file_id}``.
    """

    connector_type = "gdrive"
    # Issue #4421: needs OAuth2 access token (tier 2 = credentials/OAuth)
    tier = 2
    drive_label = "Google Drive"
    _default_extensions = _DEFAULT_EXTENSIONS
    _extra_output_properties = {"mime_type": {"type": "string", "description": "MIME type"}}

    def __init__(self, config: ConnectorConfig) -> None:
        super().__init__(config)
        cfg = config.config
        self._source_type: str = cfg.get("source_type", "mydrive")  # "mydrive" or "shared"
        self._folder_id: Optional[str] = cfg.get("folder_id")
        self._api_base: str = cfg.get("api_base", _DRIVE_API_BASE).rstrip("/")

    # ------------------------------------------------------------------
    # AbstractConnector interface
    # ------------------------------------------------------------------

    async def test_connection(self) -> bool:
        """Verify Google Drive credentials by fetching about info."""
        try:
            url = f"{self._api_base}/about"
            params = {"fields": "user"}
            result = await self._drive_request("GET", url, params=params)
            healthy = result.get("status_code") == 200
            if not healthy:
                self.logger.warning(
                    "Google Drive test_connection failed: HTTP %s",
                    result.get("status_code"),
                )
            return healthy
        except Exception as exc:
            self.logger.error("Google Drive test_connection raised: %s", exc)
            return False

    async def fetch_content(self, source_id: str) -> ContentResult | None:
        """Fetch and extract text content for a Google Drive file by ID."""
        file_id = self._file_id_of(source_id)
        if file_id is None:
            return None

        # Get file metadata first
        metadata_url = f"{self._api_base}/files/{file_id}"
        params = {"fields": _FILE_FIELDS, "supportsAllDrives": "true"}
        metadata_result = await self._drive_request("GET", metadata_url, params=params)

        file_meta = record_of(metadata_result, "name", "mimeType")
        if file_meta is None:
            self.logger.error(
                "Failed to fetch Google Drive file metadata %s: HTTP %s",
                file_id,
                metadata_result.get("status_code"),
            )
            return None

        file_name = file_meta["name"]
        mime_type = file_meta["mimeType"]
        file_ext = self._get_file_extension(file_name, mime_type).lower()

        if mime_type == _GDOC_MIME:
            text = await self._exported_text(file_id, "text/plain", "Google Doc")
        elif mime_type == _GSHEET_MIME:
            text = await self._exported_text(file_id, "text/csv", "Google Sheet")
        else:
            text = await self._file_text(file_id, file_name, file_ext)
        if text is not None:
            text = self._with_header(text, file_name, file_id, file_meta.get("webViewLink", ""))
        if text is None:
            return None

        # Update stored timestamp
        last_modified = file_meta.get("modifiedTime", "")
        if last_modified:
            await self._store_ts(source_id, last_modified)

        # Build file path from parents
        file_path = await self._build_file_path(file_meta.get("parents", []), file_name)

        return ContentResult(
            source_id=source_id,
            content=text,
            content_type="text/plain",
            metadata={
                "file_id": file_id,
                "file_name": file_name,
                "file_extension": file_ext,
                "file_path": file_path,
                "file_size": file_meta.get("size", 0),
                "last_modified": last_modified,
                "web_url": file_meta.get("webViewLink", ""),
                "drive_id": file_meta.get("driveId", ""),
                "mime_type": mime_type,
                "connector_id": self.config.connector_id,
            },
        )

    async def _exported_text(self, file_id: str, as_type: str, kind: str) -> str:
        """A Google Doc or Sheet, which has no file of its own, exported as *as_type*; empty when that is refused."""
        url = f"{self._api_base}/files/{file_id}/export"
        result = await self._drive_request("GET", url, params={"mimeType": as_type}, raw_content=True)
        if result.get("status_code") != 200:
            return ""
        return self._decoded(result.get("content", b""), "%s %s" % (kind, file_id))

    async def _file_text(self, file_id: str, file_name: str, file_ext: str) -> str | None:
        """Download a file and extract its text; None when that is not possible, which the log explains."""
        url = f"{self._api_base}/files/{file_id}"
        params = {"alt": "media", "supportsAllDrives": "true"}
        download_result = await self._drive_request("GET", url, params=params, raw_content=True)
        if download_result.get("status_code") != 200:
            self.logger.error(
                "Failed to download Google Drive file %s: HTTP %s",
                file_id,
                download_result.get("status_code"),
            )
            return None

        content_bytes = download_result.get("content", b"")
        # In a thread, as the file server connector: parsing a large file in the loop stops every request (#24403).
        return await asyncio.to_thread(self._text_by_type, content_bytes, file_id, file_name, file_ext)

    def _text_by_type(self, content_bytes: bytes, file_id: str, file_name: str, file_ext: str) -> str | None:
        """The text of a downloaded file; None for a type or a scan that gives none. Blocking."""
        if file_ext == ".docx":
            return _extract_text_from_docx(content_bytes)
        if file_ext == ".pdf":
            return self._usable_pdf_text(_extract_pdf_document(content_bytes), file_name, file_id)
        if file_ext in [".md", ".txt"]:
            return self._decoded(content_bytes, "text file %s" % file_id)
        self.logger.warning("Unsupported file type for %s: %s", file_id, file_ext)
        return None

    async def detect_changes(self, since: datetime | None = None) -> List[ChangeInfo]:
        """Return ChangeInfo for files added or modified since *since*.

        When *since* is None all files are reported as 'added'. Otherwise
        compares modifiedTime against stored Redis timestamp. Shared with
        onedrive.py via AbstractConnector._detect_changes_via_file_listing()
        (Issue #12659).
        """
        return await self._detect_changes_via_file_listing(since)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _list_all_files(self) -> List[Dict[str, Any]]:
        """List all files in the configured drive/folder (with pagination)."""
        # Build query
        query_parts = []

        # Folder constraint
        if self._folder_id:
            query_parts.append(f"'{self._folder_id}' in parents")
        elif self._source_type == "shared" and self._drive_id:
            # Root of shared drive
            pass  # Will use driveId parameter
        else:
            # My Drive root
            query_parts.append("'root' in parents")

        # Only files (not folders for now, we'll handle subfolders separately)
        query_parts.append(f"mimeType != '{_FOLDER_MIME}'")

        # Not trashed
        query_parts.append("trashed = false")

        query = " and ".join(query_parts)

        what = "files of %s" % (self._folder_id or "the whole drive")
        files = self._readable(await self._list_drive(query, _FILE_FIELDS, what))

        # Recursively list subfolders if enabled
        if self._sync_subfolders:
            subfolder_files = await self._list_subfolders()
            files.extend(subfolder_files)

        return files

    async def _list_subfolders(self) -> List[Dict[str, Any]]:
        """Recursively list all files in subfolders."""
        files: List[Dict[str, Any]] = []

        # Build query for folders
        query_parts = []

        # Folder constraint
        if self._folder_id:
            query_parts.append(f"'{self._folder_id}' in parents")
        elif self._source_type == "shared" and self._drive_id:
            pass  # Will use driveId parameter
        else:
            query_parts.append("'root' in parents")

        # Only folders
        query_parts.append(f"mimeType = '{_FOLDER_MIME}'")
        query_parts.append("trashed = false")

        query = " and ".join(query_parts)
        folders = await self._list_drive(query, "id", "subfolders of %s" % (self._folder_id or "the root"))

        # Recursively list each folder
        for folder in folders:
            if folder_id := folder.get("id", ""):
                files.extend(await self._list_folder_files(folder_id))

        return files

    async def _list_folder_files(self, folder_id: str) -> List[Dict[str, Any]]:
        """List all files in a specific folder (recursively)."""
        query = f"'{folder_id}' in parents and trashed = false"
        items = await self._list_drive(query, _FILE_FIELDS, "folder %s" % folder_id)
        files = self._readable([item for item in items if item.get("mimeType") != _FOLDER_MIME])
        for item in items:
            if item.get("mimeType") == _FOLDER_MIME and item.get("id"):
                files.extend(await self._list_folder_files(item["id"]))

        return files

    async def _list_drive(self, query: str, fields: str, what: str) -> List[Dict[str, Any]]:
        """Every entry that *query* finds, page after page, with these *fields* of each."""
        asked = {
            "q": query,
            "fields": "nextPageToken,files(%s)" % fields,
            "pageSize": "100",
            "supportsAllDrives": "true",
            "includeItemsFromAllDrives": "true",
        }
        if self._source_type == "shared" and self._drive_id:
            asked["driveId"] = self._drive_id
            asked["corpora"] = "drive"

        async def _ask(token: Any) -> Dict[str, Any]:
            params = {**asked, **({"pageToken": token} if token else {})}
            return await self._drive_request("GET", f"{self._api_base}/files", params=params)

        return await list_by_cursor(
            self.logger, "Google Drive %s" % what, _ask, "files", lambda body, _token: body.get("nextPageToken") or None
        )

    def _readable(self, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Those of *items* that are neither too large nor of a type that is not read."""
        files: List[Dict[str, Any]] = []
        for item in items:
            name, size = item.get("name", ""), int(item.get("size", 0))
            file_ext = self._get_file_extension(name, item.get("mimeType", "")).lower()
            if size > self._max_file_size:
                self.logger.debug("Skipping file %s (size %d exceeds max %d)", name, size, self._max_file_size)
            elif file_ext not in self._supported_extensions:
                self.logger.debug("Skipping file %s (extension %s not supported)", name, file_ext)
            else:
                files.append(item)
        return files

    def _file_to_source_info(self, file_item: Dict[str, Any]) -> SourceInfo | None:
        """Convert a Drive API file item to SourceInfo."""
        file_id = file_item.get("id", "")
        if not file_id:
            return None

        file_name = file_item.get("name", "")
        mime_type = file_item.get("mimeType", "")
        file_ext = self._get_file_extension(file_name, mime_type).lower()

        if file_ext not in self._supported_extensions:
            return None

        source_id = f"gdrive:{self.config.connector_id}:file:{file_id}"
        last_modified_str = file_item.get("modifiedTime", "")
        last_modified = parse_utc_iso(last_modified_str) if last_modified_str else now_utc()

        # File path will be built asynchronously when needed
        # For now just use the file name
        file_path = f"/{file_name}"

        return SourceInfo(
            source_id=source_id,
            name=file_name,
            path=file_path,
            content_type=self._get_content_type(file_ext, mime_type),
            size_bytes=int(file_item.get("size", 0)),
            last_modified=last_modified,
            metadata={
                "file_id": file_id,
                "file_name": file_name,
                "file_extension": file_ext,
                "web_url": file_item.get("webViewLink", ""),
                "drive_id": file_item.get("driveId", ""),
                "mime_type": mime_type,
            },
        )

    async def _build_file_path(self, parent_ids: List[str], file_name: str) -> str:
        """Build full file path from parent folder IDs."""
        if not parent_ids:
            return f"/{file_name}"

        # For now, just use the file name
        # TODO: Implement full path resolution by fetching parent folder names
        return f"/{file_name}"

    @staticmethod
    def _get_file_extension(file_name: str, mime_type: str) -> str:
        """Extract file extension from file name or MIME type."""
        # Handle Google native types
        if mime_type == _GDOC_MIME:
            return ".gdoc"
        elif mime_type == _GSHEET_MIME:
            return ".gsheet"

        # Regular files - extract from name
        if "." in file_name:
            return "." + file_name.rsplit(".", 1)[-1]
        return ""

    @staticmethod
    def _get_content_type(file_ext: str, mime_type: str) -> str:
        """Map file extension to MIME type."""
        # Google native types
        if mime_type == _GDOC_MIME:
            return "application/vnd.google-apps.document"
        elif mime_type == _GSHEET_MIME:
            return "application/vnd.google-apps.spreadsheet"

        # Standard types
        content_type_map = {
            ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            ".pdf": "application/pdf",
            ".md": "text/markdown",
            ".txt": "text/plain",
        }
        return content_type_map.get(file_ext.lower(), mime_type or "application/octet-stream")

    async def _drive_request(
        self,
        method: str,
        url: str,
        json_data: Dict[str, Any] | None = None,
        params: Dict[str, Any] | None = None,
        raw_content: bool = False,
    ) -> Dict[str, Any]:
        """Make an HTTP request to Google Drive API with auth and error handling.

        Args:
            method: HTTP method (GET, POST, etc.)
            url: Full URL to request
            json_data: JSON body for POST/PATCH requests
            params: Query parameters
            raw_content: If True, return raw bytes in "content" key instead of parsing JSON

        Returns:
            Dict with keys: status_code, body (or content if raw_content=True), error
        """
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
        }

        try:
            async with get_http_client().tracked_request(
                method,
                url,
                headers=headers,
                json=json_data,
                params=params,
                timeout=aiohttp.ClientTimeout(total=60.0),  # longer, for file downloads
                suppress_error_log=True,
                guard_egress=VENDOR_API_EGRESS,
            ) as resp:
                status_code = resp.status

                # Handle no-content responses
                if status_code == 204:
                    return {"status_code": 204, "body": {}}

                if raw_content:
                    content = await resp.read()
                    return {
                        "status_code": status_code,
                        "content": content,
                    }

                try:
                    body = await resp.json()
                except aiohttp.ContentTypeError:
                    body = {}

                # Log errors
                if status_code >= 400:
                    error_msg = body.get("error", {}).get("message", "Unknown error")
                    self.logger.warning(
                        "Drive API request to %s failed: HTTP %d - %s",
                        url,
                        status_code,
                        error_msg,
                    )

                return {
                    "status_code": status_code,
                    "body": body,
                    "error": body.get("error", {}).get("message") if status_code >= 400 else None,
                }

        except aiohttp.ClientError as exc:
            self.logger.error("Drive API request to %s failed: %s", url, exc)
            return {
                "status_code": 0,
                "body": {},
                "error": str(exc),
            }
        except Exception as exc:
            self.logger.error("Unexpected error in Drive API request to %s: %s", url, exc)
            return {
                "status_code": 0,
                "body": {},
                "error": str(exc),
            }
