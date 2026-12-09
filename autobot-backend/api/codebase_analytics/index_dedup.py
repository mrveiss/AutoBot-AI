# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One index job per source: the single dedup check for running and queued jobs.

A source is identified by its ``source_id``, or by its resolved ``root_path`` when the
request names no source (dev mode, #20513). The deployed backend runs several worker
processes (``backend_workers`` defaults to 4), and the running/queued state in
``scanner.py`` is process-local, so the claim on a source is an atomic ``SET key value NX
EX ttl`` in Redis through ``autobot_shared.redis_client``. The process-local dict here
mirrors it, so a single process still dedups when Redis is unreachable.

A claim is only as good as the job behind it. It has a short TTL that the running job
refreshes (``start_keepalive``), and a holder counts only while its task is live
(``_is_live``); a claim whose job died with its worker is deleted, not obeyed.
"""

import asyncio
import uuid
from datetime import datetime, timezone
from typing import Awaitable, Callable, Iterable

from api.codebase_analytics.run_status import TERMINAL_STATUSES
from autobot_shared.env_registry_analytics import (
    INDEX_CLAIM_TTL_DEFAULT_S,
    INDEX_CONTENDED_RETRY_DEFAULT_S,
    INDEX_ENQUEUE_MARK_TTL_DEFAULT_S,
)
from autobot_shared.env_utils import env_float, env_int
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client

logger = get_logger(__name__)

INDEX_CLAIM_TTL_S = env_int("AUTOBOT_CODEBASE_INDEX_CLAIM_TTL_S", INDEX_CLAIM_TTL_DEFAULT_S)
INDEX_ENQUEUE_MARK_TTL_S = env_int("AUTOBOT_CODEBASE_INDEX_ENQUEUE_MARK_TTL_S", INDEX_ENQUEUE_MARK_TTL_DEFAULT_S)
INDEX_CONTENDED_RETRY_S = env_float("AUTOBOT_CODEBASE_INDEX_CONTENDED_RETRY_S", INDEX_CONTENDED_RETRY_DEFAULT_S)
# Answer for a claim that lost a contended SET with no holder to name (the winner is mid-start).
CONTENDED = "contended"
_KEEPALIVE_INTERVAL_S = max(1, INDEX_CLAIM_TTL_S // 3)

_RUN_PREFIX = "codebase:index_run:"
_QUEUED_PREFIX = "codebase:index_queued:"

_running: dict[str, str] = {}  # source key -> task_id
_local_tasks: dict[str, asyncio.Task] = {}  # task_id -> its task, this process only
_keepalives: dict[str, asyncio.Task] = {}

# Delete only when the value is still ours: a late release must not free a newer claim.
_RELEASE_IF_OWNER = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) end return 0"
_REFRESH_IF_OWNER = (
    "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('expire', KEYS[1], ARGV[2]) end return 0"
)


def source_key(source_id: str | None, root_path: str | None) -> str:
    """The identity an index request dedups on: the source id, else the root path."""
    return f"source:{source_id}" if source_id else f"path:{root_path}"


def entry_key(entry: dict) -> str:
    """The source key of a queue entry."""
    return source_key(entry.get("source_id"), entry.get("root_path"))


def _warn_per_process(key: str, reason: object) -> None:
    """The one place Redis being unreachable is reported: dedup degrades to this process."""
    logger.warning(
        "Index dedup for %s: Redis unavailable (%s): per-process dedup only, cross-worker duplicates possible",
        key,
        reason,
    )


async def _redis(key: str):
    try:
        redis = await get_async_redis_client(database="analytics")
    except Exception as exc:
        _warn_per_process(key, exc)
        return None
    if redis is None:
        _warn_per_process(key, "no client")
    return redis


def _decode(value) -> str | None:
    return value.decode("utf-8") if isinstance(value, bytes) else value


def _recent(stamp: str | None) -> bool:
    """Whether an ISO timestamp is within the claim TTL of now."""
    try:
        age = datetime.now(tz=timezone.utc) - datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return False
    return age.total_seconds() <= INDEX_CLAIM_TTL_S


async def _is_live(task_id: str) -> bool:
    """A holder is live when its task runs in this process, or Redis shows a recent non-terminal state.

    A state not saved yet is taken as live: the job was claimed an instant ago, and a
    claim with no job behind it expires within the TTL.
    """
    local = _local_tasks.get(task_id)
    if local is not None:
        return not local.done()
    if task_id in _running.values():
        return True
    from .progress_tracker import _load_task_from_redis  # noqa: PLC0415 (progress_tracker imports this module)

    state = await _load_task_from_redis(task_id)
    if state is None:
        return True
    return state.get("status") not in TERMINAL_STATUSES and _recent(state.get("updated_at"))


async def _redis_holder(key: str) -> str | None:
    redis = await _redis(key)
    if redis is None:
        return None
    try:
        return _decode(await redis.get(f"{_RUN_PREFIX}{key}"))
    except Exception as exc:
        _warn_per_process(key, exc)
        return None


async def running_task_for(key: str) -> str | None:
    """The live task running this source, in this process or any other worker, else None.

    A holder whose task is gone (crash, restart) is released here and does not count.
    """
    holder = _running.get(key) or await _redis_holder(key)
    if holder is None:
        return None
    if await _is_live(holder):
        return holder
    logger.warning("Index claim on %s names task %s, which is not running: releasing it", key, holder)
    await release_run(key, holder)
    return None


async def _try_set(key: str, task_id: str) -> bool | None:
    """SET NX the run claim: True = won, False = another worker holds it, None = Redis unavailable."""
    redis = await _redis(key)
    if redis is None:
        return None
    try:
        return bool(await redis.set(f"{_RUN_PREFIX}{key}", task_id, nx=True, ex=INDEX_CLAIM_TTL_S))
    except Exception as exc:
        _warn_per_process(key, exc)
        return None


async def claim_run(key: str, task_id: str) -> str | None:
    """Atomically claim the right to run this source. None = claimed, else the holder's task id (or CONTENDED).

    The process-local claim stands in only when Redis is unavailable; a SET that Redis answered
    with "no" never becomes a claim, however often it is retried.
    """
    for _ in range(2):  # a holder that expired between the failed SET and the read gets one retry
        if holder := await running_task_for(key):
            return holder
        won = await _try_set(key, task_id)
        if won is not False:
            _running[key] = task_id
            return None
    return await _redis_holder(key) or CONTENDED


async def refresh_run(key: str, task_id: str) -> None:
    """Extend this job's claim; if it expired meanwhile, take it again, or name who holds it now."""
    redis = await _redis(key)
    if redis is None:
        return
    try:
        if await redis.eval(_REFRESH_IF_OWNER, 1, f"{_RUN_PREFIX}{key}", task_id, INDEX_CLAIM_TTL_S):
            return
        if await redis.set(f"{_RUN_PREFIX}{key}", task_id, nx=True, ex=INDEX_CLAIM_TTL_S):
            logger.warning("Index claim on %s had expired: re-claimed by task %s", key, task_id)
            return
        logger.warning(
            "Index claim on %s lost: task %s runs on, but %s holds it", key, task_id, await _redis_holder(key)
        )
    except Exception as exc:
        _warn_per_process(key, exc)


def start_keepalive(key: str, task_id: str, task: asyncio.Task, touch: Callable[[], Awaitable[None]]) -> None:
    """While ``task`` runs, refresh its claim and stamp its task state, every third of the TTL."""
    _local_tasks[task_id] = task

    async def _beat() -> None:
        while not task.done():
            await asyncio.sleep(_KEEPALIVE_INTERVAL_S)
            if not task.done():
                await refresh_run(key, task_id)
                await touch()

    _keepalives[task_id] = asyncio.get_running_loop().create_task(_beat())


async def release_run(key: str, task_id: str) -> None:
    """Release this source's run claim if ``task_id`` still holds it."""
    if _running.get(key) == task_id:
        del _running[key]
    _local_tasks.pop(task_id, None)
    if beat := _keepalives.pop(task_id, None):
        beat.cancel()
    redis = await _redis(key)
    if redis is None:
        return
    try:
        await redis.eval(_RELEASE_IF_OWNER, 1, f"{_RUN_PREFIX}{key}", task_id)
    except Exception as exc:
        logger.warning("Index run release failed for %s (TTL expires it): %s", key, exc)


def local_position(key: str, queue: Iterable[dict]) -> int | None:
    """1-based position of this source in a queue, or None."""
    for position, entry in enumerate(queue, start=1):
        if entry_key(entry) == key:
            return position
    return None


async def _shared_position(key: str) -> int | None:
    from .progress_tracker import _load_queue_from_redis  # noqa: PLC0415 (progress_tracker imports this module)

    return local_position(key, await _load_queue_from_redis())


async def claim_queued(key: str, queue: Iterable[dict]) -> str | None:
    """Mark this source as being queued: a token to release with, or None when it is queued or being queued.

    The queue itself (this process's, then the shared Redis list) says whether a source is
    queued. The mark, an owner-checked SET NX with a short TTL, serialises two workers
    enqueueing at once: a request that finds it held is answered as queued, and a held mark
    is never deleted by anyone but its owner (it expires by itself if its owner died).
    """
    if local_position(key, queue) is not None or await _shared_position(key) is not None:
        return None
    token = uuid.uuid4().hex
    redis = await _redis(key)
    if redis is None:
        return token
    try:
        won = await redis.set(f"{_QUEUED_PREFIX}{key}", token, nx=True, ex=INDEX_ENQUEUE_MARK_TTL_S)
    except Exception as exc:
        _warn_per_process(key, exc)
        return token
    return token if won else None


async def release_queued(key: str, token: str) -> None:
    """Clear the enqueue mark of this source if ``token`` still owns it (its queue entry is written)."""
    redis = await _redis(key)
    if redis is None:
        return
    try:
        await redis.eval(_RELEASE_IF_OWNER, 1, f"{_QUEUED_PREFIX}{key}", token)
    except Exception as exc:
        logger.warning("Index queue mark release failed for %s (TTL expires it): %s", key, exc)


async def queued_position(key: str, queue: Iterable[dict]) -> int:
    """The existing position of an already-queued source: this process's queue, else the shared one."""
    local = local_position(key, queue)
    if local is not None:
        return local
    shared = await _shared_position(key)
    return shared if shared is not None else 1


def unique_entries(entries: Iterable[dict], running_keys: Iterable[str] = ()) -> list[dict]:
    """Entries in order, first of each source only, skipping any source in ``running_keys``."""
    seen = set(running_keys)
    kept = []
    for entry in entries:
        key = entry_key(entry)
        if key not in seen:
            seen.add(key)
            kept.append(entry)
    return kept
