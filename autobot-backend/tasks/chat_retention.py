# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Celery beat task: chat history retention cleanup (GH#8995).

Removes chat sessions older than the configured TTL.  Sessions with
``keep_forever=true`` in their stored JSON are always exempt.

Safe defaults: period=0 → task is a no-op.  Nothing is deleted unless
AUTOBOT_CHAT_RETENTION_DAYS is set to a positive integer.
"""

import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Dict, Tuple

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_redis_client
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.ssot_config import config as ssot_config
from autobot_shared.ssot_constants import REDIS_KEY
from autobot_shared.worker_loop import run_in_worker_loop
from celery_app import celery_app
from tasks.retention_audit import emit_deletion_audit as _emit_deletion_audit
from tasks.retention_failure import fail_on_errors

logger = get_logger(__name__)

# Module-level constant — reads env at import time (cache.py pattern)
_CHAT_RETENTION_DAYS = ssot_config.chat_retention_days

# Redis sorted-set that maps session_id → last-update timestamp
_RECENT_KEY = "chat:recent"
# Prefix for individual session JSON blobs
_SESSION_PREFIX = "chat:session:"
# #13303: single source in REDIS_KEY.CHAT_CONVERSATION_PREFIX — was its own
# duplicated module constant here.
_CONVERSATION_PREFIX = REDIS_KEY.CHAT_CONVERSATION_PREFIX


def _is_keep_forever(raw: bytes) -> bool:
    """Return True if the stored session JSON has keep_forever set."""
    try:
        data = json.loads(raw)
        return bool(data.get("keep_forever") or data.get("keepForever"))
    except Exception:
        return False


def _parse_created_at(raw: bytes) -> datetime | None:
    """Extract createdAt timestamp from stored session JSON.

    Returns a timezone-aware datetime or None when unavailable/unparseable.
    """
    try:
        data = json.loads(raw)
        raw_ts = data.get("createdAt") or data.get("createdTime")
        if not raw_ts:
            return None
        if isinstance(raw_ts, (int, float)):
            return datetime.fromtimestamp(float(raw_ts), tz=timezone.utc)
        dt = datetime.fromisoformat(str(raw_ts))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def _prune_recent(redis_client, cutoff: datetime, dry_run: bool) -> Tuple[int, int]:
    """Prune chat:recent entries older than *cutoff*; returns ``(removed, errors)``."""
    cutoff_ts = cutoff.timestamp()
    try:
        if dry_run:
            count = redis_client.zcount(_RECENT_KEY, "-inf", cutoff_ts)
            logger.info("[DRY RUN] Would prune %d entries from %s older than %s", count, _RECENT_KEY, cutoff)
            return 0, 0
        removed = redis_client.zremrangebyscore(_RECENT_KEY, "-inf", cutoff_ts)
        if removed:
            logger.info("Pruned %d entries from %s (older than %s)", removed, _RECENT_KEY, cutoff)
        return removed, 0
    except Exception as exc:
        logger.error("Failed to prune %s: %s", _RECENT_KEY, exc)
        return 0, 1


def _expire_key(redis_client, key, kind: str, cutoff: datetime, retention_days: int, dry_run: bool) -> str | None:
    """Delete one chat key if it has expired; returns "deleted", "skipped" (keep forever) or None."""
    raw = redis_client.get(key)
    if raw is None:
        return None  # Already gone — idempotent
    if _is_keep_forever(raw):
        return "skipped"
    created_at = _parse_created_at(raw)
    if created_at is None or created_at >= cutoff:
        return None

    age_days = (datetime.now(timezone.utc) - created_at).days
    key_str = decode_redis_value(key)
    if dry_run:
        logger.info("[DRY RUN] Would delete %s (age=%dd)", key_str, age_days)
        return "deleted"
    redis_client.delete(key)
    _emit_deletion_audit(
        resource_id=key_str,
        resource_type=f"chat:{kind[:-1]}",
        extra={"age_days": age_days, "retention_days": retention_days},
    )
    logger.debug("Deleted %s (age=%dd)", key_str, age_days)
    return "deleted"


def _expire_prefix(
    redis_client, prefix: str, kind: str, cutoff: datetime, retention_days: int, dry_run: bool
) -> Counter:
    """Scan every key under *prefix*; returns a count of each outcome, "errors" included."""
    outcomes: Counter = Counter()
    cursor: int = 0
    while True:
        cursor, keys = redis_client.scan(cursor, match=f"{prefix}*", count=200)
        for key in keys:
            try:
                outcomes[_expire_key(redis_client, key, kind, cutoff, retention_days, dry_run)] += 1
            except Exception as exc:
                outcomes["errors"] += 1
                logger.error("Error processing key %s: %s", key, exc)
        if cursor == 0:
            return outcomes


def _result(sessions: int = 0, conversations: int = 0, skipped: int = 0, errors: int = 0) -> Dict[str, int]:
    """The task's result shape."""
    return {
        "deleted_sessions": sessions,
        "deleted_conversations": conversations,
        "skipped": skipped,
        "errors": errors,
    }


async def _async_cleanup_expired_chats(retention_days: int, dry_run: bool = False) -> Dict[str, int]:
    """Remove chat sessions/conversations older than retention_days.

    Idempotent: re-running against already-deleted keys is safe.
    Returns counts for deleted_sessions, deleted_conversations, skipped, errors.
    """
    if retention_days <= 0:
        logger.info("Chat retention disabled (retention_days=%d), skipping.", retention_days)
        return _result()

    redis_client = get_redis_client()
    if not redis_client:
        logger.warning("Redis client unavailable — skipping chat retention cleanup.")
        return _result()

    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    pruned, prune_errors = _prune_recent(redis_client, cutoff, dry_run)
    sessions, conversations = (
        _expire_prefix(redis_client, prefix, kind, cutoff, retention_days, dry_run)
        for prefix, kind in ((_SESSION_PREFIX, "sessions"), (_CONVERSATION_PREFIX, "conversations"))
    )
    result = _result(
        sessions=pruned + sessions["deleted"],
        conversations=conversations["deleted"],
        skipped=sessions["skipped"] + conversations["skipped"],
        errors=prune_errors + sessions["errors"] + conversations["errors"],
    )
    logger.info(
        "Chat retention: deleted_sessions=%d deleted_conversations=%d skipped=%d errors=%d "
        "retention_days=%d dry_run=%s",
        *result.values(),
        retention_days,
        dry_run,
    )
    return result


@celery_app.task(bind=True, name="tasks.cleanup_expired_chats")
def cleanup_expired_chats(self, retention_days: int = None, dry_run: bool = False) -> Dict[str, int]:
    """Remove chat sessions older than retention_days (GH#8995).

    retention_days defaults to AUTOBOT_CHAT_RETENTION_DAYS (0 = disabled).
    dry_run=True logs what would be deleted without making changes.
    """
    if retention_days is None:
        retention_days = _CHAT_RETENTION_DAYS
    return fail_on_errors(run_in_worker_loop(_async_cleanup_expired_chats(retention_days, dry_run)))
