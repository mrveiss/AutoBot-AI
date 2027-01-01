# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Moving a dead NPU worker's tasks back to the queue (#1769, #2496).

Only the tasks move: a worker that is down stays registered, and only a person removes one (#24446).
"""

import json
import time
from typing import Any

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


async def move_tasks_of_worker(redis: Any, tasks_key: str, queue_name: str, worker_id: str, max_retries: int) -> int:
    """Move each task in the worker's SET once, over all backend processes; how many this call moved.

    Only that SET is read: the global running ZSET holds the tasks of live workers too (#2985). Taking a task out of
    the SET is what claims it, so of several processes that see the worker dead, one moves it.
    """
    moved = 0
    for task_id in await redis.smembers(tasks_key):
        if await redis.srem(tasks_key, task_id):
            await _migrate_running_task(redis, task_id, queue_name, max_retries)
            moved += 1
    if moved:
        logger.info("Failover: moved %d tasks of worker %s", moved, worker_id)
    return moved


async def _migrate_running_task(redis: Any, task_id: str, queue_name: str, max_retries: int) -> None:
    """Move one task from running back to pending, or to failed once its retries are used up (#1769)."""
    tasks_hash = f"{queue_name}:tasks"
    try:
        raw = await redis.hget(tasks_hash, task_id)
        task_data = json.loads(raw) if raw else {}
        metadata = task_data.get("metadata") or {}
        retry_count = metadata.get("retry_count", 0) + 1

        await redis.zrem(f"{queue_name}:running", task_id)

        if retry_count <= max_retries:
            metadata["retry_count"] = retry_count
            task_data["metadata"] = metadata
            await redis.hset(tasks_hash, task_id, json.dumps(task_data))
            await redis.zadd(f"{queue_name}:pending", {task_id: int(time.time())})
            logger.info("Failover: re-queued task %s (retry %d/%d)", task_id, retry_count, max_retries)
        else:
            await redis.zadd(f"{queue_name}:failed", {task_id: int(time.time())})
            logger.warning("Failover: task %s exceeded max_retries (%d), moved to failed", task_id, max_retries)
    except Exception as e:
        logger.error("Failed to migrate task %s during failover: %s", task_id, e)
