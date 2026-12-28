# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One work item of the document sync queue (#4453), and the key it is stored under."""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.security.failure_description import describe_failure

logger = get_logger(__name__)

ENTRY_KEY_PREFIX = "doc_sync:entry:"


def sync_entry_key(entry_id: str) -> str:
    return f"{ENTRY_KEY_PREFIX}{entry_id}"


class SyncReason(str, Enum):
    """Why a document is being re-indexed.

    Priority ordering: lower ``_priority`` is dequeued first.
    """

    CONTENT_CHANGED = "content_changed"
    MODEL_UPDATED = "model_updated"
    MANUAL = "manual"

    @property
    def _priority(self) -> int:
        return {
            SyncReason.CONTENT_CHANGED: 0,
            SyncReason.MODEL_UPDATED: 1,
            SyncReason.MANUAL: 2,
        }[self]


class SyncStatus(str, Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    DONE = "done"
    FAILED = "failed"
    GONE = "gone"  # the file no longer exists: dropped, never retried (#20968)


class DocumentGone(Exception):
    """The entry's file no longer exists, so there is nothing to index and nothing to retry."""


# ---------------------------------------------------------------------------
# SyncQueueEntry
# ---------------------------------------------------------------------------


@dataclass
class SyncQueueEntry:
    """A single document re-indexing work item."""

    id: str
    document_path: str
    reason: SyncReason
    status: SyncStatus = SyncStatus.PENDING
    attempts: int = 0
    last_error: str | None = None
    created_at: str = field(default_factory=lambda: datetime.now(tz=timezone.utc).isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now(tz=timezone.utc).isoformat())
    claim: str = ""  # which taking of the entry is in force; empty while nobody works on it (#24148)

    def to_redis_mapping(self) -> Dict[str, str]:
        """Serialize to a flat string mapping suitable for Redis HSET."""
        return {
            "id": self.id,
            "document_path": self.document_path,
            "reason": self.reason.value,
            "status": self.status.value,
            "attempts": str(self.attempts),
            "last_error": self.last_error or "",
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "claim": self.claim,
        }

    @classmethod
    def from_redis_mapping(cls, raw: Dict[Any, Any]) -> "SyncQueueEntry":
        """Build an entry from a Redis ``hgetall`` response (bytes-safe)."""

        def _get(key: str, default: str = "") -> str:
            for k in (key, key.encode()):
                if k in raw:
                    v = raw[k]
                    return str(decode_redis_value(v))
            return default

        return cls(
            id=_get("id"),
            document_path=_get("document_path"),
            reason=SyncReason(_get("reason", SyncReason.MANUAL.value)),
            status=SyncStatus(_get("status", SyncStatus.PENDING.value)),
            attempts=int(_get("attempts", "0") or 0),
            last_error=_get("last_error") or None,
            created_at=_get("created_at"),
            updated_at=_get("updated_at"),
            claim=_get("claim"),
        )

    def to_dict(self) -> Dict[str, Any]:
        """Return a plain dict for JSON API responses."""
        d = asdict(self)
        d["reason"] = self.reason.value
        d["status"] = self.status.value
        del d["claim"]
        return d


def queue_score(reason: SyncReason) -> float:
    """Where an entry stands in the queue: the reason's priority first, then first in, first out.

    The factor 1e12 is far above ``time.time()`` (~1.76e9), so the priority always decides.
    """
    return float(reason._priority) * 1e12 + time.time()


def readable(raw: Dict[Any, Any], entry_id: str) -> SyncQueueEntry | None:
    """The stored entry; None when nothing is stored, or something that is no entry (with a line in the log)."""
    try:
        entry = SyncQueueEntry.from_redis_mapping(raw) if raw else None
        if entry is not None and entry.id != entry_id:
            raise ValueError("the stored hash holds another ID, or none")
        return entry
    except ValueError as exc:
        logger.error("sync entry %s cannot be read: %s", entry_id, describe_failure(exc))
        return None
