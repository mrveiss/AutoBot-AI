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
from knowledge.connectors.models import (
    ChangeInfo,
    ConnectorConfig,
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
# Google's own formats are exported: (what the log calls one, the format asked for).
_EXPORTS = {_GDOC_MIME: ("Google Doc", "text/plain"), _GSHEET_MIME: ("Google Sheet", "text/csv")}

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
    _modified_key = "modifiedTime"
    _link_key = "webViewLink"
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

    async def _file_metadata(self, file_id: str) -> Dict[str, Any] | None:
        """The Drive metadata of a file, or None when Drive did not answer."""
        params = {
            "fields": "id,name,mimeType,size,modifiedTime,webViewLink,parents,driveId",
            "supportsAllDrives": "true",
        }
        url = f"{self._api_base}/files/{file_id}"
        answer = await self._answered(self._drive_request, url, "fetch %s file metadata", file_id, params=params)
        return None if answer is None else answer.get("body", {})

    def _extension_of(self, file_meta: Dict[str, Any]) -> str:
        return self._get_file_extension(file_meta.get("name", ""), file_meta.get("mimeType", "")).lower()

    def _readers(self) -> Dict[str, Any]:
        return {".docx": _extract_text_from_docx, ".pdf": _extract_pdf_document}

    async def _file_text(self, file_meta: Dict[str, Any], file_id: str, extension: str) -> str | None:
        """A Google Doc or Sheet by export, any other file by download."""
        url = f"{self._api_base}/files/{file_id}"
        export = _EXPORTS.get(file_meta.get("mimeType", ""))
        if export is None:
            params = {"alt": "media", "supportsAllDrives": "true"}
            return await self._downloaded_text(self._drive_request, url, file_meta, file_id, extension, params=params)
        what, mime_type = export
        answer = await self._drive_request("GET", f"{url}/export", params={"mimeType": mime_type}, raw_content=True)
        text = None
        if answer.get("status_code") == 200:
            text = self._utf8_text(answer.get("content", b""), what, file_id)
        return self._indexable(text, file_meta.get("name", ""), file_id, file_meta.get(self._link_key, ""))

    async def _provider_metadata(self, file_meta: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "file_path": await self._build_file_path(file_meta.get("parents", []), file_meta.get("name", "")),
            "drive_id": file_meta.get("driveId", ""),
            "mime_type": file_meta.get("mimeType", ""),
        }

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
        files: List[Dict[str, Any]] = []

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
        query_parts.append("mimeType != 'application/vnd.google-apps.folder'")

        # Not trashed
        query_parts.append("trashed = false")

        query = " and ".join(query_parts)

        # API parameters
        params = {
            "q": query,
            "fields": "nextPageToken,files(id,name,mimeType,size,modifiedTime,webViewLink,parents,driveId)",
            "pageSize": "100",
            "supportsAllDrives": "true",
            "includeItemsFromAllDrives": "true",
        }

        if self._source_type == "shared" and self._drive_id:
            params["driveId"] = self._drive_id
            params["corpora"] = "drive"

        # Fetch all pages
        page_token = None
        while True:
            if page_token:
                params["pageToken"] = page_token

            url = f"{self._api_base}/files"
            result = await self._drive_request("GET", url, params=params)

            if result.get("status_code") != 200:
                self.logger.error(
                    "Failed to list Google Drive files: HTTP %s",
                    result.get("status_code"),
                )
                break

            body = result.get("body", {})
            items = body.get("files", [])

            for item in items:
                # Check file size
                size = int(item.get("size", 0))
                if size > self._max_file_size:
                    self.logger.debug(
                        "Skipping file %s (size %d exceeds max %d)",
                        item.get("name"),
                        size,
                        self._max_file_size,
                    )
                    continue

                # Check file extension
                file_name = item.get("name", "")
                mime_type = item.get("mimeType", "")
                file_ext = self._get_file_extension(file_name, mime_type).lower()
                if file_ext in self._supported_extensions:
                    files.append(item)
                else:
                    self.logger.debug(
                        "Skipping file %s (extension %s not supported)",
                        file_name,
                        file_ext,
                    )

            page_token = body.get("nextPageToken")
            if not page_token:
                break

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
        query_parts.append("mimeType = 'application/vnd.google-apps.folder'")
        query_parts.append("trashed = false")

        query = " and ".join(query_parts)

        params = {
            "q": query,
            "fields": "nextPageToken,files(id)",
            "pageSize": "100",
            "supportsAllDrives": "true",
            "includeItemsFromAllDrives": "true",
        }

        if self._source_type == "shared" and self._drive_id:
            params["driveId"] = self._drive_id
            params["corpora"] = "drive"

        # Fetch all folder pages
        page_token = None
        while True:
            if page_token:
                params["pageToken"] = page_token

            url = f"{self._api_base}/files"
            result = await self._drive_request("GET", url, params=params)

            if result.get("status_code") != 200:
                self.logger.warning(
                    "Failed to list subfolders: HTTP %s",
                    result.get("status_code"),
                )
                break

            body = result.get("body", {})
            folders = body.get("files", [])

            # Recursively list each folder
            for folder in folders:
                folder_id = folder.get("id", "")
                if folder_id:
                    folder_files = await self._list_folder_files(folder_id)
                    files.extend(folder_files)

            page_token = body.get("nextPageToken")
            if not page_token:
                break

        return files

    async def _list_folder_files(self, folder_id: str) -> List[Dict[str, Any]]:
        """List all files in a specific folder (recursively)."""
        files: List[Dict[str, Any]] = []

        # Build query for files in this folder
        query = f"'{folder_id}' in parents and trashed = false"

        params = {
            "q": query,
            "fields": "nextPageToken,files(id,name,mimeType,size,modifiedTime,webViewLink,parents,driveId)",
            "pageSize": "100",
            "supportsAllDrives": "true",
            "includeItemsFromAllDrives": "true",
        }

        if self._source_type == "shared" and self._drive_id:
            params["driveId"] = self._drive_id
            params["corpora"] = "drive"

        # Fetch all pages
        page_token = None
        while True:
            if page_token:
                params["pageToken"] = page_token

            url = f"{self._api_base}/files"
            result = await self._drive_request("GET", url, params=params)

            if result.get("status_code") != 200:
                self.logger.warning(
                    "Failed to list folder %s: HTTP %s",
                    folder_id,
                    result.get("status_code"),
                )
                break

            body = result.get("body", {})
            items = body.get("files", [])

            for item in items:
                mime_type = item.get("mimeType", "")

                # Skip folders (we'll handle them separately)
                if mime_type == "application/vnd.google-apps.folder":
                    # Recursively list subfolder
                    subfolder_id = item.get("id", "")
                    if subfolder_id:
                        subfolder_files = await self._list_folder_files(subfolder_id)
                        files.extend(subfolder_files)
                    continue

                # Check file size
                size = int(item.get("size", 0))
                if size > self._max_file_size:
                    continue

                # Check file extension
                file_name = item.get("name", "")
                file_ext = self._get_file_extension(file_name, mime_type).lower()
                if file_ext in self._supported_extensions:
                    files.append(item)

            page_token = body.get("nextPageToken")
            if not page_token:
                break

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

        content_type_map = {
            ".pdf": "application/pdf",
            ".md": "text/markdown",
            ".txt": "text/plain",
        }
        known = content_type_map.get(file_ext.lower()) or mime_type
        return known or DriveConnector._registry_media_type(file_ext, "application/octet-stream")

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
