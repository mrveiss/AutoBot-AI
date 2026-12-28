# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
web_fetch.cache — Content-hash deduplication cache backed by Redis.

Issue #7400: Foundation package for unified web search/scrape/crawl.

TTL is controlled by AUTOBOT_WEB_FETCH_CACHE_TTL env var (default 86400s = 24h).
Uses the canonical resolver pattern from chat_history/cache.py (#6743).
"""

from __future__ import annotations

import hashlib
import json

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.ssot_config import config
from constants.ttl_constants import TTL_24_HOURS
from media.document.html_extraction import EXTRACTOR_VERSION

logger = get_logger(__name__)


def _resolve_web_fetch_cache_ttl() -> int:
    """Return TTL seconds for web_fetch content cache Redis keys.

    Override via AUTOBOT_WEB_FETCH_CACHE_TTL.  Falls back to 24h (86400s).
    """
    raw = config.misc.web_fetch_cache_ttl
    # Unset is the common case: the field defaults to "" (str). Treat empty/None as
    # "use default" WITHOUT logging — only a non-empty, non-integer value is a
    # misconfiguration worth warning about (previously int("") warned on every call).
    if raw is None or raw == "":
        return TTL_24_HOURS
    try:
        value = int(raw)
    except ValueError:
        logger.warning(
            "AUTOBOT_WEB_FETCH_CACHE_TTL=%r is not an integer; falling back to %ds (24h)",
            raw,
            TTL_24_HOURS,
        )
        return TTL_24_HOURS
    if value <= 0:
        logger.warning(
            "AUTOBOT_WEB_FETCH_CACHE_TTL=%d must be positive; falling back to %ds (24h)",
            value,
            TTL_24_HOURS,
        )
        return TTL_24_HOURS
    return value


_WEB_FETCH_CACHE_TTL: int = _resolve_web_fetch_cache_ttl()

_MAX_BYTES_ENV = "AUTOBOT_WEB_FETCH_MAX_BYTES"
_DEFAULT_MAX_BYTES = 10 * 1024 * 1024  # 10 MB


def _resolve_max_bytes() -> int:
    """Return max content size in bytes from env var (default 10 MB)."""
    raw = config.misc.web_fetch_max_bytes
    return raw if raw else _DEFAULT_MAX_BYTES


WEB_FETCH_MAX_BYTES: int = _resolve_max_bytes()


def _content_cache_key(url: str, render_mode: str, profile: str) -> str:
    """Build the Redis cache key: sha256 of url, render mode, ingest profile and extractor version.

    The profile and :data:`EXTRACTOR_VERSION` are part of the key (#18826): a result
    extracted under one profile, or by an older extractor, is never served for another.
    Entries under the old ``url|render_mode`` key are simply never read again and
    expire on their TTL.
    """
    raw = f"{url}|{render_mode}|{profile}|{EXTRACTOR_VERSION}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return f"web_fetch:content:{digest}"


async def get_cached_result(url: str, render_mode: str, profile: str, redis_client) -> dict | None:
    """Return cached FetchResult payload dict or None on cache miss.

    Args:
        url: The URL to look up.
        render_mode: Render mode string (e.g. ``"auto"``).
        profile: Ingest profile string (e.g. ``"document"``).
        redis_client: Async Redis client from get_async_redis_client().
    """
    if redis_client is None:
        return None
    key = _content_cache_key(url, render_mode, profile)
    try:
        raw = await redis_client.get(key)
        if raw is None:
            return None
        return json.loads(decode_redis_value(raw))
    except Exception as exc:
        logger.warning("web_fetch cache get failed for %s: %s", url, exc)
        return None


async def set_cached_result(url: str, render_mode: str, profile: str, payload: dict, redis_client) -> None:
    """Store FetchResult payload dict in Redis with configured TTL.

    Args:
        url: The URL that was fetched.
        render_mode: Render mode string.
        profile: Ingest profile string.
        payload: Serialisable dict (FetchResult fields).
        redis_client: Async Redis client from get_async_redis_client().
    """
    if redis_client is None:
        return
    key = _content_cache_key(url, render_mode, profile)
    try:
        serialized = json.dumps(payload, ensure_ascii=False)
        await redis_client.setex(key, _WEB_FETCH_CACHE_TTL, serialized)
    except Exception as exc:
        logger.warning("web_fetch cache set failed for %s: %s", url, exc)
