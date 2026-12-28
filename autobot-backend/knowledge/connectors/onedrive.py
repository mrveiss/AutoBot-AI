# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
OneDrive / SharePoint Knowledge Connector (Issue #9004)

Indexes documents from OneDrive personal/business and SharePoint document
libraries into the AutoBot knowledge base via Microsoft Graph API.

Supported file types:
- Word documents (.docx) - full text extraction
- Excel spreadsheets (.xlsx) - sheet content as text
- PDF documents (.pdf) - text extraction
- PowerPoint presentations (.pptx) - slide text
- Markdown files (.md) - raw content

Config keys (under ``ConnectorConfig.config``):
    token (str): Microsoft Graph API access token (OAuth2). Required.
    source_type (str): "onedrive" or "sharepoint". Default "onedrive".
    drive_id (str): Specific drive ID to sync. Optional for OneDrive (uses default),
                    required for SharePoint document libraries.
    site_id (str): SharePoint site ID. Required when source_type is "sharepoint".
    folder_path (str): Specific folder path to sync. Default "/" (root).
    sync_subfolders (bool): Recursively sync subfolders. Default True.
    max_file_size_mb (int): Skip files larger than this. Default 100MB.
    supported_extensions (list[str]): File extensions to index.
                                      Default [".docx", ".xlsx", ".pdf", ".pptx", ".md"].
"""

import io
from datetime import datetime
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import aiohttp

from autobot_shared.http_client import get_http_client
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.time_utils import now_utc, parse_utc_iso
from knowledge.connectors.base import VENDOR_API_EGRESS
from knowledge.connectors.content_extraction import extract_pdf_document as _extract_pdf_document
from knowledge.connectors.content_extraction import extract_text_from_docx as _extract_text_from_docx
from knowledge.connectors.drive_base import DriveConnector
from knowledge.connectors.egress import next_link_on_base
from knowledge.connectors.models import (
    ChangeInfo,
    ConnectorConfig,
    SourceInfo,
)
from knowledge.connectors.registry import ConnectorRegistry

logger = get_logger(__name__)

_GRAPH_API_BASE = "https://graph.microsoft.com/v1.0"
# Issue #12659: TTL for the connector-specific _load_ts()/_store_ts()
# override below (key prefix now derives from AbstractConnector._ts_redis_key()).
_REDIS_TS_TTL = 86400 * 30  # 30 days

# Default supported extensions
_DEFAULT_EXTENSIONS = [".docx", ".xlsx", ".pdf", ".pptx", ".md", ".txt"]

# Max file size in bytes (default 100MB)
_DEFAULT_MAX_FILE_SIZE = 100 * 1024 * 1024


def _extract_text_from_xlsx(content_bytes: bytes) -> str | None:
    """Extract text from Excel .xlsx file (all sheets as text)."""
    try:
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(content_bytes), read_only=True, data_only=True)
        sheets_text = []
        for sheet in wb:
            sheet_lines = [f"## Sheet: {sheet.title}"]
            for row in sheet.iter_rows(values_only=True):
                row_text = "\t".join(str(cell) if cell is not None else "" for cell in row)
                if row_text.strip():
                    sheet_lines.append(row_text)
            sheets_text.append("\n".join(sheet_lines))
        return "\n\n".join(sheets_text)
    except Exception as exc:
        logger.warning("Failed to extract text from XLSX: %s", exc)
        return None


def _extract_text_from_pptx(content_bytes: bytes) -> str | None:
    """Extract text from PowerPoint .pptx file."""
    try:
        from pptx import Presentation

        prs = Presentation(io.BytesIO(content_bytes))
        slides_text = []
        for slide_num, slide in enumerate(prs.slides, start=1):
            slide_lines = [f"## Slide {slide_num}"]
            for shape in slide.shapes:
                if hasattr(shape, "text") and shape.text.strip():
                    slide_lines.append(shape.text)
            if len(slide_lines) > 1:  # Only add if there's text
                slides_text.append("\n".join(slide_lines))
        return "\n\n".join(slides_text)
    except Exception as exc:
        logger.warning("Failed to extract text from PPTX: %s", exc)
        return None


# Issue #12659: detect_changes()/_classify_change() live on AbstractConnector
# (_detect_changes_via_file_listing()). _load_ts()/_store_ts() stay as overrides below:
# this connector's `redis is None` guard and strict `isinstance(value, str)` check
# differ from the other connectors' copies and the base would drop them.


@ConnectorRegistry.register("onedrive")
class OneDriveConnector(DriveConnector):
    """Knowledge connector for OneDrive and SharePoint document libraries.

    Indexes documents from OneDrive personal/business or SharePoint libraries
    into the AutoBot knowledge base. Supports incremental sync via last-modified
    timestamp comparison.

    Each file becomes one KB fact keyed by ``onedrive:{connector_id}:file:{file_id}``.
    """

    connector_type = "onedrive"
    # Issue #4421: needs OAuth2 access token (tier 2 = credentials/OAuth)
    tier = 2
    drive_label = "OneDrive"
    _modified_key = "lastModifiedDateTime"
    _link_key = "webUrl"
    _default_extensions = _DEFAULT_EXTENSIONS
    _extra_output_properties = {
        "site_id": {"type": "string", "description": "SharePoint site ID (if applicable)"},
    }
    # Issue #12659: Graph API's per-file last-modified key (base default is
    # "modifiedTime", which matches gdrive.py's Drive API field instead).
    _modified_time_field = "lastModifiedDateTime"

    def __init__(self, config: ConnectorConfig) -> None:
        super().__init__(config)
        cfg = config.config
        self._source_type: str = cfg.get("source_type", "onedrive")  # "onedrive" or "sharepoint"
        self._site_id: Optional[str] = cfg.get("site_id")
        self._folder_path: str = cfg.get("folder_path", "/")
        self._graph_url: str = cfg.get("graph_api_base", _GRAPH_API_BASE).rstrip("/")

    # ------------------------------------------------------------------
    # AbstractConnector interface
    # ------------------------------------------------------------------

    async def test_connection(self) -> bool:
        """Verify OneDrive/SharePoint credentials by fetching drive metadata."""
        try:
            drive_url = await self._get_drive_url()
            result = await self._graph_request("GET", drive_url)
            healthy = result.get("status_code") == 200
            if not healthy:
                self.logger.warning(
                    "OneDrive test_connection failed: HTTP %s",
                    result.get("status_code"),
                )
            return healthy
        except Exception as exc:
            self.logger.error("OneDrive test_connection raised: %s", exc)
            return False

    async def _file_url(self, file_id: str) -> str:
        return f"{await self._get_drive_url()}/items/{file_id}"

    async def _file_metadata(self, file_id: str) -> Dict[str, Any] | None:
        """The Graph metadata of a file, or None when Graph did not answer."""
        url = await self._file_url(file_id)
        answer = await self._answered(self._graph_request, url, "fetch %s file metadata", file_id)
        return None if answer is None else answer.get("body", {})

    def _extension_of(self, file_meta: Dict[str, Any]) -> str:
        return self._get_file_extension(file_meta.get("name", "")).lower()

    def _readers(self) -> Dict[str, Any]:
        return {
            ".docx": _extract_text_from_docx,
            ".xlsx": _extract_text_from_xlsx,
            ".pdf": _extract_pdf_document,
            ".pptx": _extract_text_from_pptx,
        }

    async def _file_text(self, file_meta: Dict[str, Any], file_id: str, extension: str) -> str | None:
        url = f"{await self._file_url(file_id)}/content"
        return await self._downloaded_text(self._graph_request, url, file_meta, file_id, extension)

    async def _provider_metadata(self, file_meta: Dict[str, Any]) -> Dict[str, Any]:
        parent = file_meta.get("parentReference", {})
        return {
            "file_path": parent.get("path", ""),
            "drive_id": parent.get("driveId", ""),
            "site_id": self._site_id or "",
        }

    async def detect_changes(self, since: datetime | None = None) -> List[ChangeInfo]:
        """Return ChangeInfo for files added or modified since *since*.

        When *since* is None all files are reported as 'added'. Otherwise
        compares lastModifiedDateTime against stored Redis timestamp. Shared
        with gdrive.py via AbstractConnector._detect_changes_via_file_listing()
        (Issue #12659).
        """
        return await self._detect_changes_via_file_listing(since)

    async def _load_ts(self, source_id: str) -> str | None:
        """Load last-modified timestamp for a source from Redis.

        Issue #12659: kept as a connector-specific override — see module
        docstring above the class for why this isn't folded into
        AbstractConnector._load_ts().
        """
        try:
            from autobot_shared.redis_client import get_redis_client

            redis = get_redis_client(database="knowledge")
            if redis is None:
                self.logger.warning("Redis client unavailable for load_ts")
                return None
            key = self._ts_redis_key(source_id)
            value = redis.get(key)
            if hasattr(value, "__await__"):
                value = await value
            text = decode_redis_value(value)
            return text if isinstance(text, str) else None
        except Exception as exc:
            self.logger.warning("Redis load_ts failed for %s: %s", source_id, exc)
            return None

    async def _store_ts(self, source_id: str, ts: str) -> None:
        """Store last-modified timestamp for a source in Redis (Issue #12659 override)."""
        try:
            from autobot_shared.redis_client import get_redis_client

            redis = get_redis_client(database="knowledge")
            if redis is None:
                self.logger.warning("Redis client unavailable for store_ts")
                return
            key = self._ts_redis_key(source_id)
            result = redis.set(key, ts, ex=_REDIS_TS_TTL)
            if hasattr(result, "__await__"):
                await result
        except Exception as exc:
            self.logger.warning("Redis store_ts failed for %s: %s", source_id, exc)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _get_drive_url(self) -> str:
        """Build the Graph API drive endpoint URL based on configuration."""
        if self._source_type == "sharepoint":
            if not self._site_id:
                raise ValueError("site_id required when source_type is 'sharepoint'")
            if self._drive_id:
                return f"{self._graph_url}/sites/{self._site_id}/drives/{self._drive_id}"
            else:
                # Use default document library
                return f"{self._graph_url}/sites/{self._site_id}/drive"
        else:  # onedrive
            if self._drive_id:
                return f"{self._graph_url}/drives/{self._drive_id}"
            else:
                # Use current user's default drive
                return f"{self._graph_url}/me/drive"

    async def _list_all_files(self) -> List[Dict[str, Any]]:
        """List all files in the configured drive/folder (with pagination)."""
        drive_url = await self._get_drive_url()

        # Build folder item URL
        if self._folder_path == "/":
            folder_url = f"{drive_url}/root/children"
        else:
            # Encode path for URL
            encoded_path = quote(self._folder_path.strip("/"), safe="")
            folder_url = f"{drive_url}/root:/{encoded_path}:/children"

        files: List[Dict[str, Any]] = []
        next_url = folder_url

        while next_url:
            result = await self._graph_request("GET", next_url)
            if result.get("status_code") != 200:
                self.logger.error(
                    "Failed to list OneDrive files: HTTP %s",
                    result.get("status_code"),
                )
                break

            body = result.get("body", {})
            items = body.get("value", [])

            for item in items:
                if "file" in item:  # It's a file, not a folder
                    # Check file size
                    size = item.get("size", 0)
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
                    file_ext = self._get_file_extension(file_name).lower()
                    if file_ext in self._supported_extensions:
                        files.append(item)
                    else:
                        self.logger.debug(
                            "Skipping file %s (extension %s not supported)",
                            file_name,
                            file_ext,
                        )
                elif "folder" in item and self._sync_subfolders:
                    # Recursively list subfolder
                    subfolder_files = await self._list_folder_recursive(item.get("id", ""))
                    files.extend(subfolder_files)

            next_url = next_link_on_base(body.get("@odata.nextLink"), self._graph_url, self.logger)

        return files

    async def _list_folder_recursive(self, folder_id: str) -> List[Dict[str, Any]]:
        """Recursively list all files in a folder by ID."""
        drive_url = await self._get_drive_url()
        folder_url = f"{drive_url}/items/{folder_id}/children"
        files: List[Dict[str, Any]] = []
        next_url = folder_url

        while next_url:
            result = await self._graph_request("GET", next_url)
            if result.get("status_code") != 200:
                self.logger.warning(
                    "Failed to list folder %s: HTTP %s",
                    folder_id,
                    result.get("status_code"),
                )
                break

            body = result.get("body", {})
            items = body.get("value", [])

            for item in items:
                if "file" in item:
                    size = item.get("size", 0)
                    if size > self._max_file_size:
                        continue

                    file_name = item.get("name", "")
                    file_ext = self._get_file_extension(file_name).lower()
                    if file_ext in self._supported_extensions:
                        files.append(item)
                elif "folder" in item and self._sync_subfolders:
                    subfolder_files = await self._list_folder_recursive(item.get("id", ""))
                    files.extend(subfolder_files)

            next_url = next_link_on_base(body.get("@odata.nextLink"), self._graph_url, self.logger)

        return files

    def _file_to_source_info(self, file_item: Dict[str, Any]) -> SourceInfo | None:
        """Convert a Graph API file item to SourceInfo."""
        file_id = file_item.get("id", "")
        if not file_id:
            return None

        file_name = file_item.get("name", "")
        file_ext = self._get_file_extension(file_name).lower()

        if file_ext not in self._supported_extensions:
            return None

        source_id = f"onedrive:{self.config.connector_id}:file:{file_id}"
        last_modified_str = file_item.get("lastModifiedDateTime", "")
        last_modified = parse_utc_iso(last_modified_str) if last_modified_str else now_utc()

        # Build path from parent reference
        parent_ref = file_item.get("parentReference", {})
        parent_path = parent_ref.get("path", "")
        # Extract the actual folder path from the full path format
        # e.g., "/drive/root:/Documents" -> "/Documents"
        if "/root:" in parent_path:
            folder_path = parent_path.split("/root:", 1)[1]
        else:
            folder_path = "/"
        full_path = f"{folder_path}/{file_name}".replace("//", "/")

        return SourceInfo(
            source_id=source_id,
            name=file_name,
            path=full_path,
            content_type=self._get_content_type(file_ext, file_item.get("file", {}).get("mimeType", "")),
            size_bytes=file_item.get("size", 0),
            last_modified=last_modified,
            metadata={
                "file_id": file_id,
                "file_name": file_name,
                "file_extension": file_ext,
                "web_url": file_item.get("webUrl", ""),
                "drive_id": parent_ref.get("driveId", ""),
                "site_id": self._site_id or "",
            },
        )

    @staticmethod
    def _get_file_extension(file_name: str) -> str:
        """Extract file extension from file name."""
        if "." in file_name:
            return "." + file_name.rsplit(".", 1)[-1]
        return ""

    @staticmethod
    def _get_content_type(file_ext: str, mime_type: str = "") -> str:
        """Map file extension to MIME type."""
        content_type_map = {
            ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            ".pdf": "application/pdf",
            ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            ".md": "text/markdown",
            ".txt": "text/plain",
        }
        fallback = mime_type or DriveConnector._registry_media_type(file_ext, "application/octet-stream")
        return content_type_map.get(file_ext.lower(), fallback)

    async def _graph_request(
        self,
        method: str,
        url: str,
        json_data: Dict[str, Any] | None = None,
        params: Dict[str, Any] | None = None,
        raw_content: bool = False,
    ) -> Dict[str, Any]:
        """Make an HTTP request to Microsoft Graph API with auth and error handling.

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
            client = get_http_client()
            async with client.tracked_request(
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
                        "Graph API request to %s failed: HTTP %d - %s",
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
            self.logger.error("Graph API request to %s failed: %s", url, exc)
            return {
                "status_code": 0,
                "body": {},
                "error": str(exc),
            }
        except Exception as exc:
            self.logger.error("Unexpected error in Graph API request to %s: %s", url, exc)
            return {
                "status_code": 0,
                "body": {},
                "error": str(exc),
            }
