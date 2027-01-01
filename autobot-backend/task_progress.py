# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The stored progress snapshots of ``TaskExecutionTracker`` (#6506, #17268).

One snapshot per task, at ``operation:{task_id}:progress``, also published on a per-task and a global
channel. A snapshot written with a lifetime expires with it and is listed under its operation type in
``operations:index:{operation_type}``, so its records can be found without scanning the store.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any, Dict, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value

logger = get_logger(__name__)

PROGRESS_CHANNEL_GLOBAL = "operations:progress"
PROGRESS_KEY_PREFIX = "operation:"
PROGRESS_KEY_SUFFIX = ":progress"
PROGRESS_INDEX_PREFIX = "operations:index:"


def progress_key(task_id: str) -> str:
    """The key, and the per-task channel, of one task's snapshot."""
    return f"{PROGRESS_KEY_PREFIX}{task_id}{PROGRESS_KEY_SUFFIX}"


def _parse(data: Any) -> Dict[str, Any] | None:
    return None if data is None else json.loads(decode_redis_value(data))


async def _index(redis_client, operation_type: str, task_id: str, ttl_seconds: int) -> None:
    """List *task_id* under its type until its snapshot expires, dropping the entries that did."""
    index = f"{PROGRESS_INDEX_PREFIX}{operation_type}"
    now = time.time()
    await redis_client.zremrangebyscore(index, "-inf", now)
    await redis_client.zadd(index, {task_id: now + ttl_seconds})


class TaskProgressStore:
    """Progress methods of the tracker; the class that takes them gives ``_progress_client``."""

    async def _progress_client(self):
        raise NotImplementedError

    async def _require_progress_client(self):
        client = await self._progress_client()
        if client is None:
            raise ConnectionError("The progress store is not available")
        return client

    async def update_progress(
        self,
        task_id: str,
        progress_percent: float,
        current_step: str = "",
        items_processed: int = 0,
        total_items: int = 0,
        estimated_remaining: float = 0.0,
        details: Dict[str, Any] | None = None,
        operation_type: str = "",
        name: str = "",
        status: str = "running",
        ttl_seconds: int | None = None,
    ) -> bool:
        """Store the latest progress snapshot of a task and publish it (#6506 Phase 2 of #6495).

        The wire format mirrors the legacy ``OperationProgressTracker``; ``task_id`` is its
        ``operation_id``. *ttl_seconds* gives the snapshot a lifetime and lists it under
        *operation_type*. Answers ``False`` when it could not be stored; it never raises.
        """
        try:
            redis_client = await self._progress_client()
            if redis_client is None:
                return False
            progress = {
                "current_step": current_step,
                "progress_percent": progress_percent,
                "items_processed": items_processed,
                "total_items": total_items,
                "estimated_remaining": estimated_remaining,
                "last_update": datetime.now(tz=timezone.utc).isoformat(),
                "details": details or {},
            }
            envelope = {"type": "operation_progress", "operation_id": task_id, "operation_type": operation_type}
            payload = json.dumps({**envelope, "name": name, "status": status, "progress": progress})
            await self._store_snapshot(redis_client, task_id, payload, operation_type, ttl_seconds)
            return True
        except Exception as e:
            logger.warning("Failed to broadcast progress update for %s: %s", task_id, e)
            return False

    async def _store_snapshot(
        self, redis_client, task_id: str, payload: str, operation_type: str, ttl_seconds: int | None
    ) -> None:
        key = progress_key(task_id)
        if ttl_seconds is None:
            await redis_client.set(key, payload)
        else:
            await redis_client.set(key, payload, ex=ttl_seconds)
            if operation_type:
                await _index(redis_client, operation_type, task_id, ttl_seconds)
        await redis_client.publish(key, payload)
        await redis_client.publish(PROGRESS_CHANNEL_GLOBAL, payload)

    async def read_progress(self, task_id: str) -> Dict[str, Any] | None:
        """The latest snapshot, or ``None`` when there is none. A store failure raises."""
        client = await self._require_progress_client()
        return _parse(await client.get(progress_key(task_id)))

    async def get_progress(self, task_id: str) -> Dict[str, Any] | None:
        """``read_progress`` that answers ``None`` when the store fails too (#6506)."""
        try:
            return await self.read_progress(task_id)
        except Exception as e:
            logger.warning("Failed to read progress for %s: %s", task_id, e)
            return None

    async def list_progress(self, operation_type: str) -> List[Dict[str, Any]]:
        """The live snapshots of *operation_type* that were written with a lifetime. A store failure raises."""
        client = await self._require_progress_client()
        ids = await client.zrangebyscore(f"{PROGRESS_INDEX_PREFIX}{operation_type}", time.time(), "+inf")
        if not ids:
            return []
        found = await client.mget([progress_key(decode_redis_value(task_id)) for task_id in ids])
        return [_parse(data) for data in found if data is not None]

    async def delete_progress(self, task_id: str) -> bool:
        """Remove one snapshot and its listing; ``False`` when there was none. A store failure raises."""
        client = await self._require_progress_client()
        key = progress_key(task_id)
        snapshot = _parse(await client.get(key))
        if snapshot is None:
            return False
        if snapshot.get("operation_type"):
            await client.zrem(f"{PROGRESS_INDEX_PREFIX}{snapshot['operation_type']}", task_id)
        return bool(await client.delete(key))
