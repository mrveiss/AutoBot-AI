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


#: One step, so a task is never in no set and no queue: a process that stops before it leaves the task in the worker's
#: SET for the next round. The SET is emptied last and asked first, so of several processes one moves the task. A
#: script is not rolled back, hence the queue first: when that write fails, nothing has changed.
#: KEYS: worker SET, task hash, queue to move to, running ZSET. ARGV: task ID, score, task data ("" leaves it).
_MOVE_TASK = """
if redis.call('SISMEMBER', KEYS[1], ARGV[1]) == 0 then
    return 0
end
redis.call('ZADD', KEYS[3], ARGV[2], ARGV[1])
if ARGV[3] ~= '' then
    redis.call('HSET', KEYS[2], ARGV[1], ARGV[3])
end
redis.call('ZREM', KEYS[4], ARGV[1])
redis.call('SREM', KEYS[1], ARGV[1])
return 1
"""


async def move_tasks_of_worker(redis: Any, tasks_key: str, queue_name: str, worker_id: str, max_retries: int) -> int:
    """Move each task in the worker's SET once, over all backend processes; how many this call moved.

    Only that SET is read: the global running ZSET holds the tasks of live workers too (#2985). A task that could not
    be moved stays in the SET, and the next round tries it again.
    """
    moved = 0
    for task_id in await redis.smembers(tasks_key):
        try:
            moved += await _move_running_task(redis, tasks_key, task_id, queue_name, max_retries)
        except Exception as e:
            logger.error("Failed to migrate task %s during failover: %s", task_id, e)
    if moved:
        logger.info("Failover: moved %d tasks of worker %s", moved, worker_id)
    return moved


async def _move_running_task(redis: Any, tasks_key: str, task_id: str, queue_name: str, max_retries: int) -> int:
    """Move one task from running back to pending, or to failed when it cannot run again (#1769); 1 if moved."""
    tasks_hash = f"{queue_name}:tasks"
    raw = await redis.hget(tasks_hash, task_id)
    task_data = json.loads(raw) if raw else {}
    metadata = task_data.get("metadata") or {}
    retry_count = metadata.get("retry_count", 0) + 1
    retried = bool(raw) and retry_count <= max_retries  # with no stored entry there is nothing to run again
    updated = ""
    if retried:
        metadata["retry_count"] = retry_count
        task_data["metadata"] = metadata
        updated = json.dumps(task_data)
    target = f"{queue_name}:pending" if retried else f"{queue_name}:failed"
    keys = (tasks_key, tasks_hash, target, f"{queue_name}:running")
    if not await redis.eval(_MOVE_TASK, len(keys), *keys, task_id, int(time.time()), updated):
        return 0  # another process moved it
    if retried:
        logger.info("Failover: re-queued task %s (retry %d/%d)", task_id, retry_count, max_retries)
    elif not raw:
        logger.warning("Failover: task %s has no stored entry, moved to failed", task_id)
    else:
        logger.warning("Failover: task %s exceeded max_retries (%d), moved to failed", task_id, max_retries)
    return 1
