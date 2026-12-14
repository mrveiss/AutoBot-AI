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
(``_is_live``: the local task or the Redis state); a claim whose job died with its worker is deleted, not obeyed.
"""

import asyncio
import math
import uuid
from datetime import datetime, timezone
from typing import Iterable

from api.codebase_analytics.run_status import TERMINAL_STATUSES
from autobot_shared.env_registry_analytics import (
    INDEX_CLAIM_TTL_DEFAULT_S,
    INDEX_CONTENDED_RETRY_DEFAULT_S,
    INDEX_ENQUEUE_MARK_TTL_DEFAULT_S,
)
from autobot_shared.env_utils import env_float_clamped, env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from constants.path_constants import PATH

logger = get_logger(__name__)

_CONTENDED_RETRY_MAX_S = 5.0  # a re-read delay, not a wait: the POST has a 60 s deadline


def _contended_retry_s() -> float:
    """The delay before re-reading a contended claim: finite, 0 (re-read at once) to the cap; else the default."""
    value = env_float_clamped(
        "AUTOBOT_CODEBASE_INDEX_CONTENDED_RETRY_S", INDEX_CONTENDED_RETRY_DEFAULT_S, 0.0, _CONTENDED_RETRY_MAX_S
    )
    return value if math.isfinite(value) else INDEX_CONTENDED_RETRY_DEFAULT_S


# A TTL below 1 s is refused by Redis (SET ... EX), which the handlers would read as an outage (#22435).
INDEX_CLAIM_TTL_S = env_int_clamped("AUTOBOT_CODEBASE_INDEX_CLAIM_TTL_S", INDEX_CLAIM_TTL_DEFAULT_S, 1)
INDEX_ENQUEUE_MARK_TTL_S = env_int_clamped(
    "AUTOBOT_CODEBASE_INDEX_ENQUEUE_MARK_TTL_S", INDEX_ENQUEUE_MARK_TTL_DEFAULT_S, 1
)
INDEX_CONTENDED_RETRY_S = _contended_retry_s()
# Answer for a claim that lost a contended SET with no holder to name (the winner is mid-start).
CONTENDED = "contended"
KEEPALIVE_INTERVAL_S = max(1, INDEX_CLAIM_TTL_S // 3)

_RUN_PREFIX = "codebase:index_run:"
_QUEUED_PREFIX = "codebase:index_queued:"
_BEAT_PREFIX = "codebase:index_beat:"  # a job's sign of life; its task state is the child's, never the supervisor's

_running: dict[str, str] = {}  # source key -> task_id
_local_tasks: dict[str, asyncio.Task] = {}  # task_id -> its task, this process only
_keepalives: dict[str, asyncio.Task] = {}

# Delete only when the value is still ours: a late release must not free a newer claim.
_RELEASE_IF_OWNER = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) end return 0"
_REFRESH_IF_OWNER = (
    "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('expire', KEYS[1], ARGV[2]) end return 0"
)


def source_key(source_id: str | None, root_path: str | None) -> str:
    """The identity an index request dedups on: the source id, else the root path (default: the project root)."""
    return f"source:{source_id}" if source_id else f"path:{root_path or PATH.PROJECT_ROOT}"


def graph_key(source_id: str) -> str:
    """The claim key of a source's code-graph build, distinct from the analytics ``source:`` claim (#22435).

    The graph build (AST index into the code-graph collection) and the analytics scan are different jobs
    with different task ids and status stores, so one never blocks or masquerades as the other.
    """
    return f"graph:{source_id}"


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
    from .progress_tracker import _load_task_from_redis  # noqa: PLC0415 (progress_tracker imports this module)

    state = await _load_task_from_redis(task_id)
    if state is None:
        return True
    if state.get("status") in TERMINAL_STATUSES:
        return False
    return _recent(state.get("updated_at")) or await _beat_is_fresh(task_id)


async def _beat_is_fresh(task_id: str) -> bool:
    """Whether the job's supervisor has refreshed its sign of life within the claim TTL."""
    redis = await _redis(task_id)
    if redis is None:
        return False
    try:
        return bool(await redis.get(f"{_BEAT_PREFIX}{task_id}"))
    except Exception as exc:
        _warn_per_process(task_id, exc)
        return False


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


async def _stamp_beat(redis, task_id: str) -> None:
    await redis.set(f"{_BEAT_PREFIX}{task_id}", "1", ex=INDEX_CLAIM_TTL_S)


async def refresh_run(key: str, task_id: str) -> bool:
    """Extend this job's claim and stamp its sign of life. False = another task holds the source now.

    If the claim expired meanwhile it is taken again. The task state in Redis is never
    written here: it belongs to the indexing worker, which reports its own progress.
    """
    redis = await _redis(key)
    if redis is None:
        return True
    try:
        await _stamp_beat(redis, task_id)
        if await redis.eval(_REFRESH_IF_OWNER, 1, f"{_RUN_PREFIX}{key}", task_id, INDEX_CLAIM_TTL_S):
            return True
        if await redis.set(f"{_RUN_PREFIX}{key}", task_id, nx=True, ex=INDEX_CLAIM_TTL_S):
            logger.warning("Index claim on %s had expired: re-claimed by task %s", key, task_id)
            return True
        logger.warning(
            "Index claim on %s lost: task %s is stopped, %s holds it", key, task_id, await _redis_holder(key)
        )
        return False
    except Exception as exc:
        _warn_per_process(key, exc)
        return True


async def holds_run(key: str, task_id: str) -> bool:
    """Fencing check: False only when another task holds this source's claim now (#22435).

    Read-only, so it never touches the new owner's state. A claim that expired with no new
    owner, or an unreachable Redis, is not a loss: nobody else is writing, and the job's
    keepalive re-claims it or cancels the job.
    """
    redis = await _redis(key)
    if redis is None:
        return True
    try:
        holder = _decode(await redis.get(f"{_RUN_PREFIX}{key}"))
    except Exception as exc:
        _warn_per_process(key, exc)
        return True
    return holder is None or holder == task_id


def start_keepalive(key: str, task_id: str, task: asyncio.Task) -> None:
    """While ``task`` runs, refresh its claim every third of the TTL; a job that lost its claim is cancelled.

    Cancelling the task kills and reaps its worker subprocess, so two workers never index one source at once.
    """
    _local_tasks[task_id] = task

    async def _beat() -> None:
        while not task.done():
            await asyncio.sleep(KEEPALIVE_INTERVAL_S)
            if not task.done() and not await refresh_run(key, task_id):
                task.cancel()
                return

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
    if not won:
        return None
    # Another worker may have queued and released between the check above and this SET: look again under the mark.
    if local_position(key, queue) is not None or await _shared_position(key) is not None:
        await release_queued(key, token)
        return None
    return token


async def release_queued(key: str, token: str) -> None:
    """Clear the enqueue mark of this source if ``token`` still owns it (its queue entry is written)."""
    redis = await _redis(key)
    if redis is None:
        return
    try:
        await redis.eval(_RELEASE_IF_OWNER, 1, f"{_QUEUED_PREFIX}{key}", token)
    except Exception as exc:
        logger.warning("Index queue mark release failed for %s (TTL expires it): %s", key, exc)


async def find_queued(key: str, queue: Iterable[dict]) -> int | None:
    """The position of this source in this process's queue, else in the shared one, else None."""
    local = local_position(key, queue)
    return local if local is not None else await _shared_position(key)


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
