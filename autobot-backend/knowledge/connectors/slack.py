# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Slack Knowledge Connector (Issue #10538)

Ingests Slack channel/thread history into the AutoBot knowledge base so chat
discussions become searchable via ``kb.search``. Complements
``integrations/slack_integration.py``, which only pushes outbound
notifications/approvals and does not ingest history.

SCAFFOLD NOTE: This connector is registered only when the
``kb_enterprise_connectors`` feature flag is enabled
(``AUTOBOT_FEATURE_KB_ENTERPRISE_CONNECTORS=true`` — see
``knowledge/connectors/__init__.py``). No credentials are hardcoded; the
values below are documentation placeholders only.

Config keys (under ``ConnectorConfig.config``):
    token (str): Slack bot token (``xoxb-...``) with
        ``channels:history``, ``groups:history`` and ``channels:read``
        scopes. Required. Canonical ``BearerAuth`` field (Issue #12221) —
        matches ``auth_schema()`` below so the auth-schema validation and
        credential-store encryption path actually secures the field the
        connector reads.
    channel_ids (list[str]): Slack channel IDs to sync. Required.
    sync_threads (bool): Also ingest thread replies. Default True.
    oldest (str): Slack ``ts`` lower bound for the initial sync. Default "0".
    page_size (int): Messages per page (Slack API ``limit``). Default 200.
    slack_api_base (str): Override API base URL (optional; for testing).
"""

from datetime import datetime
from typing import Any, Dict, List, Optional

import aiohttp

from autobot_shared.auth import BearerAuth
from autobot_shared.env_registry_connectors import SLACK_LOOKBACK_BOUNDS_DAYS, SLACK_LOOKBACK_DEFAULT_DAYS
from autobot_shared.env_utils import env_int_clamped
from autobot_shared.http_client import get_http_client
from autobot_shared.logging_manager import get_logger
from autobot_shared.slack_api import SLACK_API_BASE
from autobot_shared.time_utils import now_utc
from knowledge.connectors.base import VENDOR_API_EGRESS, AbstractConnector, RetryableError
from knowledge.connectors.listing import list_by_cursor, listing_answer, read_by_cursor
from knowledge.connectors.models import (
    ChangeInfo,
    ConnectorConfig,
    ContentResult,
    SourceInfo,
)
from knowledge.connectors.registry import ConnectorRegistry

logger = get_logger(__name__)

#: Days before the last sync from which an incremental run lists messages, to see edits and new replies (#24246).
SLACK_LOOKBACK_DAYS = env_int_clamped(
    "AUTOBOT_SLACK_LOOKBACK_DAYS", SLACK_LOOKBACK_DEFAULT_DAYS, *SLACK_LOOKBACK_BOUNDS_DAYS
)


# Issue #12659: _load_ts()/_store_ts() moved to AbstractConnector — this
# connector's Redis prefix ("connector:slack:ts:") matches the base class
# default derived from connector_type, so no override is needed.


@ConnectorRegistry.register("slack")
class SlackConnector(AbstractConnector):
    """Knowledge connector that ingests Slack channel/thread history.

    Each top-level message becomes one KB fact keyed by
    ``slack:{connector_id}:channel:{channel_id}:ts:{message_ts}``. Thread
    replies are appended to the parent message's content when
    ``sync_threads`` is enabled, so a thread ingests as a single fact.

    Change detection compares each channel's newest message ``ts`` against a
    Redis-cached checkpoint so only new/updated messages are re-fetched.
    """

    connector_type = "slack"
    # Issue #4421: needs a Slack bot token — free to create, so tier 1.
    tier = 1
    max_concurrency = 4

    @classmethod
    def auth_schema(cls) -> type:
        """Slack requires a bearer bot token — Issue #8145."""
        return BearerAuth

    @classmethod
    def output_schema(cls) -> Dict[str, Any]:
        """Return JSONSchema for ContentResult.metadata (Issue #8147)."""
        return {
            "type": "object",
            "required": ["slack_channel_id", "slack_message_ts"],
            "properties": {
                "slack_channel_id": {"type": "string", "description": "Slack channel ID"},
                "slack_message_ts": {"type": "string", "description": "Message timestamp (Slack ts)"},
                "slack_permalink": {"type": "string", "description": "Permalink to the message"},
                "slack_author": {"type": "string", "description": "Author user ID"},
                "thread_reply_count": {"type": "integer", "description": "Number of thread replies included"},
            },
        }

    def __init__(self, config: ConnectorConfig) -> None:
        super().__init__(config)
        cfg = config.config
        self._token: str = cfg.get("token", "")
        self._channel_ids: List[str] = cfg.get("channel_ids", [])
        self._sync_threads: bool = cfg.get("sync_threads", True)
        self._oldest: str = cfg.get("oldest", "0")
        self._page_size: int = int(cfg.get("page_size", 200))
        self._base_url: str = cfg.get("slack_api_base", SLACK_API_BASE).rstrip("/")

    # ------------------------------------------------------------------
    # AbstractConnector interface
    # ------------------------------------------------------------------

    async def test_connection(self) -> bool:
        """Verify the bot token via ``auth.test``."""
        result = await self._slack_post("/auth.test")
        healthy = result.get("status_code") == 200 and result.get("body", {}).get("ok") is True
        if not healthy:
            self.logger.warning("Slack test_connection failed: %s", result.get("body", {}).get("error"))
        return healthy

    async def discover_sources(self) -> List[SourceInfo]:
        """Return a SourceInfo for every top-level message in every configured channel."""
        sources: List[SourceInfo] = []
        for channel_id in self._channel_ids:
            messages = await self._history(channel_id, oldest=self._oldest)
            for message in messages:
                sources.append(_message_to_source_info(self.config.connector_id, channel_id, message))
        return sources

    async def fetch_content(self, source_id: str) -> Optional[ContentResult]:
        """Fetch a message (and optionally its thread) for *source_id*."""
        channel_id, ts = _parse_source_id(source_id)
        if channel_id is None:
            self.logger.error("Malformed Slack source_id: %s", source_id)
            return None

        messages = await self._history(channel_id, oldest=ts, latest=ts, inclusive=True, limit=1)
        if not messages:
            self.logger.error("Slack message not found: channel=%s ts=%s", channel_id, ts)
            return None

        message = messages[0]
        reply_count = 0
        text_parts = [_message_to_text(message)]
        if self._sync_threads and message.get("thread_ts") == ts and message.get("reply_count", 0) > 0:
            replies = await self._replies(channel_id, ts)
            reply_count = len(replies)
            text_parts.extend(_message_to_text(r) for r in replies)

        await self._store_ts(channel_id, ts)
        return ContentResult(
            source_id=source_id,
            content="\n\n".join(p for p in text_parts if p.strip()),
            content_type="text/plain",
            metadata={
                "slack_channel_id": channel_id,
                "slack_message_ts": ts,
                "slack_permalink": message.get("permalink", ""),
                "slack_author": message.get("user", ""),
                "thread_reply_count": reply_count,
                "connector_type": self.connector_type,
            },
        )

    async def detect_changes(self, since: Optional[datetime] = None) -> List[ChangeInfo]:
        """Return ChangeInfo for messages posted, edited or answered after *since*.

        Slack lists a message under the time it was posted, so the listing begins
        ``SLACK_LOOKBACK_DAYS`` before *since* and keeps from that span only what was touched (#24246).
        """
        changes: List[ChangeInfo] = []
        for channel_id in self._channel_ids:
            oldest = self._since_to_ts(since, SLACK_LOOKBACK_DAYS * 86400)
            stored = await self._load_ts(channel_id)
            messages = await self._history(channel_id, oldest=oldest)
            newest_ts = stored
            for message in messages:
                if not _touched_since(message, since):
                    continue
                ts = message.get("ts", "")
                change_type = "added" if stored is None or ts > stored else "modified"
                changes.append(
                    ChangeInfo(
                        source_id=_build_source_id(self.config.connector_id, channel_id, ts),
                        change_type=change_type,
                        timestamp=now_utc(),
                        details={"channel_id": channel_id, "ts": ts},
                        version=_message_version(message),
                    )
                )
                if newest_ts is None or ts > newest_ts:
                    newest_ts = ts
            if newest_ts is not None and newest_ts != stored:
                await self._store_ts(channel_id, newest_ts)
        return changes

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _since_to_ts(since: Optional[datetime], earlier_s: int = 0) -> str:
        """The Slack ``ts`` lower bound *earlier_s* seconds before *since*; "0" without one."""
        if since is None:
            return "0"
        return "%f" % max(since.timestamp() - earlier_s, 0)

    async def _history(
        self,
        channel_id: str,
        oldest: str = "0",
        latest: Optional[str] = None,
        inclusive: bool = False,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Fetch messages from ``conversations.history``, handling pagination; with *limit*, one page only."""
        asked: Dict[str, Any] = {"channel": channel_id, "oldest": oldest, "limit": limit or self._page_size}
        if latest is not None:
            asked["latest"] = latest
        if inclusive:
            asked["inclusive"] = "true"

        return await list_by_cursor(
            self.logger,
            "Slack channel %s" % channel_id,
            lambda cursor: self._slack_page("/conversations.history", asked, cursor),
            "messages",
            _next_cursor if limit is None else lambda _body, _cursor: None,
        )

    async def _replies(self, channel_id: str, thread_ts: str) -> List[Dict[str, Any]]:
        """Fetch every page of thread replies (excluding the parent) via ``conversations.replies``."""
        asked = {"channel": channel_id, "ts": thread_ts, "limit": self._page_size}
        messages, fault = await read_by_cursor(
            lambda cursor: self._slack_page("/conversations.replies", asked, cursor), "messages", _next_cursor
        )
        if fault:  # Without them the message would count as read and its replies as absent (#24189).
            raise RuntimeError("Slack conversations.replies failed for %s/%s: %s" % (channel_id, thread_ts, fault))
        return [m for m in messages if m.get("ts") != thread_ts]

    async def _slack_page(self, endpoint: str, asked: Dict[str, Any], cursor: Any) -> Dict[str, Any]:
        """One page of messages. Slack refuses with HTTP 200 and ``ok: false``, which is an answer without any."""
        payload = {**asked, **({"cursor": cursor} if cursor else {})}
        result = await listing_answer(self, lambda: self._slack_post(endpoint, payload))
        body = result.get("body")
        if isinstance(body, dict) and body.get("ok"):
            return result
        error = body.get("error") if isinstance(body, dict) else None
        self.logger.error("Slack %s failed for %s: %s", endpoint, asked["channel"], error)
        return {"status_code": result.get("status_code"), "body": {}}

    async def _slack_post(self, endpoint: str, json_data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Make an authenticated POST request to the Slack Web API."""
        url = "%s%s" % (self._base_url, endpoint)
        headers = {
            "Authorization": "Bearer %s" % self._token,
            "Content-Type": "application/json; charset=utf-8",
        }
        try:
            timeout = aiohttp.ClientTimeout(total=30.0)
            async with get_http_client().tracked_request(
                "POST",
                url,
                headers=headers,
                json=json_data or {},
                timeout=timeout,
                suppress_error_log=True,
                guard_egress=VENDOR_API_EGRESS,
            ) as resp:
                if resp.status == 429:
                    raise RetryableError("Slack rate-limited", status_code=429)
                if resp.status >= 500:
                    raise RetryableError("Slack server error %d" % resp.status, status_code=resp.status)
                body = await resp.json(content_type=None)
                return {"status_code": resp.status, "body": body}
        except RetryableError:
            raise
        except aiohttp.ClientError as exc:
            self.logger.warning("Slack request to %s failed: %s", url, exc)
            return {"status_code": 0, "body": {"ok": False, "error": str(exc)}}


# ---------------------------------------------------------------------------
# Module-level helpers (no state)
# ---------------------------------------------------------------------------


def _build_source_id(connector_id: str, channel_id: str, ts: str) -> str:
    return "slack:%s:channel:%s:ts:%s" % (connector_id, channel_id, ts)


def _parse_source_id(source_id: str) -> tuple:
    parts = source_id.split(":")
    # Format: slack:{connector_id}:channel:{channel_id}:ts:{ts}
    if len(parts) != 6 or parts[2] != "channel" or parts[4] != "ts":
        return None, None
    return parts[3], parts[5]


def _next_cursor(body: Any, _cursor: Any) -> Optional[str]:
    """The next page Slack names; None after the last one, empty when it says only that there is more."""
    cursor = (body.get("response_metadata") or {}).get("next_cursor") or ""
    return cursor or ("" if body.get("has_more") else None)


def _message_to_source_info(connector_id: str, channel_id: str, message: Dict[str, Any]) -> SourceInfo:
    ts = message.get("ts", "")
    try:
        last_modified = datetime.fromtimestamp(float(ts), tz=now_utc().tzinfo)
    except (ValueError, TypeError):
        last_modified = now_utc()
    return SourceInfo(
        source_id=_build_source_id(connector_id, channel_id, ts),
        name=_message_to_text(message)[:80],
        path=message.get("permalink", ""),
        content_type="text/plain",
        size_bytes=0,
        last_modified=last_modified,
        metadata={"channel_id": channel_id, "ts": ts, "user": message.get("user", "")},
    )


def _message_version(message: Dict[str, Any]) -> str:
    """When the message was edited and its thread last answered; empty for one that nobody touched."""
    return " ".join(t for t in ((message.get("edited") or {}).get("ts"), message.get("latest_reply")) if t)


def _touched_since(message: Dict[str, Any], since: Optional[datetime]) -> bool:
    """Whether the message was posted, edited or answered at or after *since*; every one without a *since*.

    An edit of a reply moves neither time of the message that began the thread, so it is not seen.
    """
    if since is None:
        return True
    times = (message.get("ts"), (message.get("edited") or {}).get("ts"), message.get("latest_reply"))
    return any(float(when) >= since.timestamp() for when in times if when)


def _message_to_text(message: Dict[str, Any]) -> str:
    author = message.get("user", "unknown")
    text = message.get("text", "")
    return "[%s] %s" % (author, text)


__all__ = ["SlackConnector"]
