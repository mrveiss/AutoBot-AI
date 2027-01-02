# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Notion Knowledge Connector (Issue #4099)

Ingests Notion database rows and page content into the AutoBot knowledge base.
Supports incremental sync via last-edited-time comparison and Redis-backed
content-hash caching to avoid re-ingesting unchanged pages.
Issue #8145: Declares auth_schema() -> BearerAuth so the API layer can validate
the required ``token`` field before persisting the config.

Config keys (under ``ConnectorConfig.config``):
    token (str): Notion integration secret.
    database_ids (list[str]): Database IDs to sync. Required.
    page_size (int): Rows per query batch. Default 100.
    notion_api_base (str): Override API base URL (optional; for testing).

A page's blocks are read with the blocks nested under them, down to ``AUTOBOT_NOTION_BLOCK_DEPTH`` levels.
"""

from datetime import datetime
from typing import Any, Dict, List, Tuple

import aiohttp

from autobot_shared.auth import BearerAuth
from autobot_shared.content_digest import content_digest
from autobot_shared.env_registry_connectors import NOTION_BLOCK_DEPTH_BOUNDS, NOTION_BLOCK_DEPTH_DEFAULT
from autobot_shared.env_utils import env_int_clamped
from autobot_shared.http_client import get_http_client
from autobot_shared.logging_manager import get_logger
from autobot_shared.notion_utils import extract_title as _extract_title
from autobot_shared.time_utils import now_utc, parse_utc_iso
from knowledge.connectors.base import VENDOR_API_EGRESS, AbstractConnector, RetryableError
from knowledge.connectors.listing import list_by_cursor, listing_answer, read_by_cursor, record_of
from knowledge.connectors.models import (
    ChangeInfo,
    ConnectorConfig,
    ContentResult,
    SourceInfo,
)
from knowledge.connectors.registry import ConnectorRegistry

logger = get_logger(__name__)

_NOTION_API_BASE = "https://api.notion.com/v1"
_NOTION_VERSION = "2022-06-28"
_REDIS_HASH_KEY_PREFIX = "connector:notion:hash:"
#: Levels of blocks read under a page (#24390): 1 is only the blocks directly under it.
NOTION_BLOCK_DEPTH = env_int_clamped(
    "AUTOBOT_NOTION_BLOCK_DEPTH", NOTION_BLOCK_DEPTH_DEFAULT, *NOTION_BLOCK_DEPTH_BOUNDS
)
#: Blocks whose children are a page or a database of their own, not a part of this page's text.
_OWN_PAGES = ("child_page", "child_database")
#: Faults of a nested level that asking again does not change: it is not shared with the integration, or is gone.
_CLOSED = ("HTTP 403", "HTTP 404")


@ConnectorRegistry.register("notion")
class NotionConnector(AbstractConnector):
    """Knowledge connector that pulls content from Notion databases.

    Each database row (page) becomes a knowledge source.  Page block text is
    concatenated and stored as a single KB fact keyed by the page ID.

    Change detection compares ``last_edited_time`` from the Notion API against
    a Redis-cached value so network-only calls drive sync decisions.
    """

    connector_type = "notion"
    # Issue #4421: needs a free Notion integration token (config.token).
    tier = 1

    @classmethod
    def auth_schema(cls) -> type:
        """Notion requires a bearer token (integration secret) — Issue #8145."""
        return BearerAuth

    def __init__(self, config: ConnectorConfig) -> None:
        super().__init__(config)
        cfg = config.config
        self._token: str = cfg.get("token", "")
        self._database_ids: List[str] = cfg.get("database_ids", [])
        self._page_size: int = int(cfg.get("page_size", 100))
        self._base_url: str = cfg.get("notion_api_base", _NOTION_API_BASE).rstrip("/")

    # ------------------------------------------------------------------
    # AbstractConnector interface
    # ------------------------------------------------------------------

    async def test_connection(self) -> bool:
        """Verify Notion credentials by fetching the bot user."""
        result = await self._notion_request("GET", "/users/me")
        healthy = result.get("status_code") == 200
        if not healthy:
            self.logger.warning("Notion test_connection failed: HTTP %s", result.get("status_code"))
        return healthy

    async def discover_sources(self) -> List[SourceInfo]:
        """Return a SourceInfo for every accessible page across all configured databases."""
        sources: List[SourceInfo] = []
        for db_id in self._database_ids:
            pages = await self._query_all_pages(db_id)
            for page in pages:
                sources.append(_page_to_source_info(page, db_id))
        return sources

    async def fetch_content(self, source_id: str) -> ContentResult | None:
        """Fetch block text for the Notion page identified by *source_id* (page ID)."""
        page_result = await self._notion_request("GET", "/pages/%s" % source_id)
        page_body = record_of(page_result, "last_edited_time", "properties")
        if page_body is None:
            self.logger.error(
                "Failed to fetch Notion page %s: HTTP %s",
                source_id,
                page_result.get("status_code"),
            )
            return None

        unread: List[str] = []
        blocks = await self._read_blocks(source_id, unread=unread)
        if blocks is None:  # the title, or a part, would replace the page's whole text (#24189, #24245)
            return None

        text = _blocks_to_text(blocks)
        title = _extract_title(page_body)
        if title:
            text = "%s\n\n%s" % (title, text)

        # Update stored hash so future incremental syncs are accurate
        if text.strip():
            content_hash = content_digest(text)
            await self._store_hash(source_id, content_hash)

        if last_edited := page_body["last_edited_time"]:
            await self._store_ts(source_id, last_edited)

        return ContentResult(
            source_id=source_id,
            content=text,
            content_type="text/plain",
            unread=unread,
            metadata={
                "notion_page_id": source_id,
                "notion_page_url": page_body.get("url", ""),
                "notion_title": title,
                "last_edited_time": last_edited,
                "connector_id": self.config.connector_id,
            },
        )

    async def detect_changes(self, since: datetime | None = None) -> List[ChangeInfo]:
        """Return ChangeInfo for pages added or modified since *since*.

        When *since* is None all pages are reported as 'added'.  Otherwise the
        page's ``last_edited_time`` is compared against the stored Redis hash
        timestamp.
        """
        changes: List[ChangeInfo] = []
        for db_id in self._database_ids:
            pages = await self._query_all_pages(db_id)
            for page in pages:
                page_id = page.get("id", "")
                last_edited = page.get("last_edited_time", "")
                change = await self._classify_change(page_id, last_edited, since)
                if change:
                    changes.append(change)
        return changes

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _query_all_pages(self, database_id: str) -> List[Dict[str, Any]]:
        """Fetch all page rows from a Notion database (handles pagination)."""

        async def _ask(cursor: Any) -> Dict[str, Any]:
            payload = {"page_size": self._page_size, **({"start_cursor": cursor} if cursor else {})}
            path = "/databases/%s/query" % database_id
            return await listing_answer(self, lambda: self._notion_request("POST", path, json_data=payload))

        return await list_by_cursor(self.logger, "Notion database %s" % database_id, _ask, "results", _next_cursor)

    async def _read_blocks(
        self, block_id: str, level: int = 1, unread: List[str] | None = None
    ) -> List[Dict[str, Any]] | None:
        """The blocks under a page or block, each followed by what is nested in it: the order of the page (#24390).

        None when a level could not be read, so that a part never replaces the page's text. A nested level that is
        refused for good is kept as far as it was read, and named in *unread*, else the page could never be stored.
        Blocks below ``NOTION_BLOCK_DEPTH`` levels are left out, and named in *unread* too.
        """
        children, fault = await self._read_children(block_id)
        if fault:
            self.logger.error("Failed to read every block under Notion block %s: %s", block_id, fault)
            if level == 1 or fault not in _CLOSED:
                return None
            if unread is not None:
                unread.append("part of what is under Notion block %s (%s)" % (block_id, fault))
        blocks: List[Dict[str, Any]] = []
        for block in children:
            blocks.append(block)
            if not block.get("has_children") or block.get("type") in _OWN_PAGES:
                continue
            if level >= NOTION_BLOCK_DEPTH:
                self.logger.warning("Notion block %s holds blocks below the depth limit: not read", block.get("id"))
                if unread is not None:
                    unread.append("what is under Notion block %s (below the depth limit)" % block.get("id"))
                continue
            nested = await self._read_blocks(block["id"], level + 1, unread)
            if nested is None:
                return None
            blocks.extend(nested)
        return blocks

    async def _read_children(self, block_id: str) -> Tuple[List[Dict[str, Any]], str]:
        """The blocks directly under *block_id*, and why they are not all; that is empty when they are."""

        async def _ask(cursor: Any) -> Dict[str, Any]:
            suffix = "&start_cursor=%s" % cursor if cursor else ""
            url = "/blocks/%s/children?page_size=100%s" % (block_id, suffix)
            return await self.fetch_with_retry(lambda: self._blocks_answer(url))

        return await read_by_cursor(_ask, "results", _next_cursor)

    async def _blocks_answer(self, endpoint: str) -> Dict[str, Any]:
        """One answer for a page's blocks; a rate limit or a server error is raised, to be tried again."""
        result = await self._notion_request("GET", endpoint)
        status = result.get("status_code", 0)
        if status == 429 or status >= 500:
            raise RetryableError("Notion answered HTTP %d" % status, status_code=status)
        return result

    async def _classify_change(
        self,
        page_id: str,
        last_edited: str,
        since: datetime | None,
    ) -> ChangeInfo | None:
        """Return ChangeInfo when the page is new or was edited after *since*."""
        if since is None:
            return ChangeInfo(
                source_id=page_id,
                change_type="added",
                timestamp=now_utc(),
                details={"last_edited_time": last_edited},
                version=last_edited,
            )

        stored_ts = await self._load_ts(page_id)
        if stored_ts is None or last_edited > stored_ts:
            change_type = "added" if stored_ts is None else "modified"
            return ChangeInfo(
                source_id=page_id,
                change_type=change_type,
                timestamp=now_utc(),
                details={"last_edited_time": last_edited},
                version=last_edited,
            )
        return None

    async def _store_hash(self, page_id: str, content_hash: str) -> None:
        """Persist content hash for *page_id* in Redis."""
        try:
            from autobot_shared.redis_client import get_async_redis_client

            redis = await get_async_redis_client(database="knowledge")
            if redis is None:
                self.logger.warning("Redis client unavailable for store_hash")
                return
            await redis.set("%s%s" % (_REDIS_HASH_KEY_PREFIX, page_id), content_hash)
        except Exception as exc:
            self.logger.warning("Redis store_hash failed for %s: %s", page_id, exc)

    async def _notion_request(
        self,
        method: str,
        endpoint: str,
        json_data: Dict[str, Any] | None = None,
    ) -> Dict[str, Any]:
        """Make an authenticated Notion API request."""
        url = "%s%s" % (self._base_url, endpoint)
        headers = {
            "Authorization": "Bearer %s" % self._token,
            "Notion-Version": _NOTION_VERSION,
            "Content-Type": "application/json",
        }
        try:
            timeout = aiohttp.ClientTimeout(total=30.0)
            async with get_http_client().tracked_request(
                method,
                url,
                headers=headers,
                json=json_data,
                timeout=timeout,
                suppress_error_log=True,
                guard_egress=VENDOR_API_EGRESS,
            ) as resp:
                body = await resp.json(content_type=None)
                return {"status_code": resp.status, "body": body}
        except aiohttp.ClientError as exc:
            self.logger.warning("Notion request to %s failed: %s", url, exc)
            return {"status_code": 0, "error": str(exc)}


# ------------------------------------------------------------------
# Module-level helpers (no state)
# ------------------------------------------------------------------


def _next_cursor(body: Any, _cursor: Any) -> str | None:
    """The next page a Notion list names; None after the last one, empty when it says only that there is one."""
    cursor = body.get("next_cursor") or ""
    return cursor if body.get("has_more", bool(cursor)) else None


def _page_to_source_info(page: Dict[str, Any], database_id: str) -> SourceInfo:
    """Build a SourceInfo from a Notion page object."""
    page_id = page.get("id", "")
    last_edited = page.get("last_edited_time", "")
    try:
        last_modified = parse_utc_iso(last_edited)
    except (ValueError, AttributeError):
        last_modified = now_utc()

    return SourceInfo(
        source_id=page_id,
        name=_extract_title(page),
        path=page.get("url", ""),
        content_type="text/plain",
        size_bytes=0,
        last_modified=last_modified,
        metadata={
            "notion_database_id": database_id,
            "notion_page_url": page.get("url", ""),
            "last_edited_time": last_edited,
        },
    )


def _blocks_to_text(blocks: List[Dict[str, Any]]) -> str:
    """Convert Notion block children to plain text."""
    parts: List[str] = []
    for block in blocks:
        block_type = block.get("type", "")
        block_data = block.get(block_type, {})
        # A table row, nested under its table, holds a list of cells instead of one rich text (#24390).
        cells = block_data.get("cells") or [block_data.get("rich_text", [])]
        texts = ["".join(rt.get("plain_text", "") for rt in cell) for cell in cells]
        if any(texts):
            parts.append(" | ".join(texts))
    return "\n".join(parts)


# Issue #12659: _extract_title() single-sourced in autobot_shared/notion_utils.py
# (was byte-identical to integrations/notion_integration.py's copy) —
# imported at the top of this module as `extract_title as _extract_title`.
