# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One index job per source: the single dedup check for running and queued jobs.

A source is identified by its ``source_id``, or by its resolved ``root_path`` when the
request names no source (dev mode, #20513). The deployed backend runs several worker
processes (``backend_workers`` defaults to 4), and the running/queued state in
``scanner.py`` is process-local, so the claim on a source is an atomic ``SET key value NX
EX ttl`` in Redis through ``autobot_shared.redis_client``. The process-local dicts here
mirror it, so a single process still dedups when Redis is unreachable.
"""

from typing import Iterable

from autobot_shared.env_utils import env_int
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from constants.ttl_constants import TTL_24_HOURS

logger = get_logger(__name__)

# A claim outlives a crashed worker for at most this long; normal end releases it at once.
INDEX_CLAIM_TTL_S = env_int("AUTOBOT_CODEBASE_INDEX_CLAIM_TTL_S", TTL_24_HOURS)

_RUN_PREFIX = "codebase:index_run:"
_QUEUED_PREFIX = "codebase:index_queued:"

_running: dict[str, str] = {}  # source key -> task_id
_queued: set[str] = set()

# Delete only when the value is still ours: a late release must not free a newer claim.
_RELEASE_IF_OWNER = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) end return 0"


def source_key(source_id: str | None, root_path: str | None) -> str:
    """The identity an index request dedups on: the source id, else the root path."""
    return f"source:{source_id}" if source_id else f"path:{root_path}"


def entry_key(entry: dict) -> str:
    """The source key of a queue entry."""
    return source_key(entry.get("source_id"), entry.get("root_path"))


async def _redis():
    try:
        return await get_async_redis_client(database="analytics")
    except Exception as exc:
        logger.debug("Redis unavailable for index dedup (using process-local state): %s", exc)
        return None


async def running_task_for(key: str) -> str | None:
    """The task id running this source, in this process or any other worker, else None."""
    if key in _running:
        return _running[key]
    redis = await _redis()
    if redis is None:
        return None
    try:
        holder = await redis.get(f"{_RUN_PREFIX}{key}")
    except Exception as exc:
        logger.debug("Index run lookup failed (non-fatal): %s", exc)
        return None
    return holder.decode("utf-8") if isinstance(holder, bytes) else holder


async def claim_run(key: str, task_id: str) -> str | None:
    """Atomically claim the right to run this source. None = claimed, else the holder's task id."""
    if key in _running:
        return _running[key]
    redis = await _redis()
    if redis is not None:
        try:
            if not await redis.set(f"{_RUN_PREFIX}{key}", task_id, nx=True, ex=INDEX_CLAIM_TTL_S):
                return await running_task_for(key) or task_id
        except Exception as exc:
            logger.debug("Index run claim failed in Redis (process-local only): %s", exc)
    _running[key] = task_id
    return None


async def release_run(key: str, task_id: str) -> None:
    """Release this source's run claim if ``task_id`` still holds it."""
    if _running.get(key) == task_id:
        del _running[key]
    redis = await _redis()
    if redis is None:
        return
    try:
        await redis.eval(_RELEASE_IF_OWNER, 1, f"{_RUN_PREFIX}{key}", task_id)
    except Exception as exc:
        logger.debug("Index run release failed (non-fatal; TTL expires it): %s", exc)


async def claim_queued(key: str) -> bool:
    """Atomically mark this source queued. False = it already is (here or in another worker)."""
    if key in _queued:
        return False
    redis = await _redis()
    if redis is not None:
        try:
            if not await redis.set(f"{_QUEUED_PREFIX}{key}", "1", nx=True, ex=INDEX_CLAIM_TTL_S):
                return False
        except Exception as exc:
            logger.debug("Index queue claim failed in Redis (process-local only): %s", exc)
    _queued.add(key)
    return True


async def release_queued(key: str) -> None:
    """Clear the queued mark of this source (it started, or was dequeued)."""
    _queued.discard(key)
    redis = await _redis()
    if redis is None:
        return
    try:
        await redis.delete(f"{_QUEUED_PREFIX}{key}")
    except Exception as exc:
        logger.debug("Index queue release failed (non-fatal; TTL expires it): %s", exc)


def local_position(key: str, queue: Iterable[dict]) -> int | None:
    """1-based position of this source in a queue, or None."""
    for position, entry in enumerate(queue, start=1):
        if entry_key(entry) == key:
            return position
    return None


async def queued_position(key: str, queue: Iterable[dict]) -> int:
    """The existing position of an already-queued source: this process's queue, else the shared one."""
    local = local_position(key, queue)
    if local is not None:
        return local
    from .progress_tracker import _load_queue_from_redis  # noqa: PLC0415 (progress_tracker imports this module)

    shared = local_position(key, await _load_queue_from_redis())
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
