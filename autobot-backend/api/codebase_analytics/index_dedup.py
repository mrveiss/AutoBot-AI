# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One index job per source: the single dedup check for running and queued jobs.

A source is identified by its ``source_id``, or by its resolved ``root_path`` when the
request names no source (dev mode, #20513). The deployed backend runs several worker
processes (``backend_workers`` defaults to 4), and the running/queued state in
``scanner.py`` is process-local, so the claim on a source is one atomic script in Redis (``SET key value NX
EX ttl`` plus its last-owner mark) through ``autobot_shared.redis_client``. The process-local dict here
mirrors it, so a single process still dedups when Redis is unreachable.

A claim is only as good as the job behind it. It has a short TTL that the running job
refreshes (``start_keepalive``), and a holder counts only while its task is live
(``_is_live``: the local task or the Redis state); a claim whose job died with its worker is deleted, not obeyed.
"""

import asyncio
import time
import uuid
from datetime import datetime, timezone
from typing import Iterable

from api.codebase_analytics.run_status import TERMINAL_STATUSES
from autobot_shared.env_registry_analytics import (
    INDEX_CLAIM_TTL_DEFAULT_S,
    INDEX_CONTENDED_RETRY_DEFAULT_S,
    INDEX_ENQUEUE_MARK_TTL_DEFAULT_S,
    INDEX_LAST_OWNER_TTL_DEFAULT_S,
    INDEX_LAST_OWNER_TTL_MIN_S,
)
from autobot_shared.env_utils import env_float, env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.redis_utils import delete_if_value
from autobot_shared.ssot_config import config
from constants.path_constants import PATH

logger = get_logger(__name__)

_CONTENDED_RETRY_MAX_S = 5.0  # a re-read delay, not a wait: the POST has a 60 s deadline


def _contended_retry_s() -> float:
    """The delay before re-reading a contended claim: 0 (re-read at once) to the cap; NaN or junk gives the default."""
    value = env_float("AUTOBOT_CODEBASE_INDEX_CONTENDED_RETRY_S", INDEX_CONTENDED_RETRY_DEFAULT_S, reject_nan=True)
    clamped = min(max(value, 0.0), _CONTENDED_RETRY_MAX_S)  # +/-inf lands on a bound
    if clamped != value:
        logger.warning("AUTOBOT_CODEBASE_INDEX_CONTENDED_RETRY_S=%s is out of range: using %s s", value, clamped)
    return clamped


# A TTL below 1 s is refused by Redis (SET ... EX), which the handlers would read as an outage (#22435).
# The minimum accepted TTL, 1 s, is still renewed in time: the keepalive runs every third of it (below).
INDEX_CLAIM_TTL_S = env_int_clamped("AUTOBOT_CODEBASE_INDEX_CLAIM_TTL_S", INDEX_CLAIM_TTL_DEFAULT_S, 1)
INDEX_ENQUEUE_MARK_TTL_S = env_int_clamped(
    "AUTOBOT_CODEBASE_INDEX_ENQUEUE_MARK_TTL_S", INDEX_ENQUEUE_MARK_TTL_DEFAULT_S, 1
)
# The last-owner mark must outlive any lapse window of the claim: far above the claim TTL, never below its floor.
INDEX_LAST_OWNER_TTL_S = env_int_clamped(
    "AUTOBOT_CODEBASE_INDEX_LAST_OWNER_TTL_S",
    INDEX_LAST_OWNER_TTL_DEFAULT_S,
    max(INDEX_LAST_OWNER_TTL_MIN_S, INDEX_CLAIM_TTL_S * 10),
)
INDEX_CONTENDED_RETRY_S = _contended_retry_s()
# Marks a queue entry Redis could not take: it exists in this process only, so no shared claim can be won for it.
LOCAL_ONLY = "local_only"
# Answer for a claim that lost a contended SET with no holder to name (the winner is mid-start).
CONTENDED = "contended"


def _keepalive_interval(ttl_s: float) -> float:
    """Seconds between claim renewals: a third of the TTL, so two renewals fit before it lapses (#22435)."""
    return ttl_s / 3


KEEPALIVE_INTERVAL_S = _keepalive_interval(INDEX_CLAIM_TTL_S)

_RUN_PREFIX = "codebase:index_run:"
_QUEUED_PREFIX = "codebase:index_queued:"
_BEAT_PREFIX = "codebase:index_beat:"  # a job's sign of life; its task state is the child's, never the supervisor's
# The task that claimed a source last, expiring only after INDEX_LAST_OWNER_TTL_S (days, so it outlives any lapse
# window): it tells a lapsed claim nobody took (the run may renew it) from one a later run claimed and finished
# with (that run is superseded and writes nothing more).
_LAST_PREFIX = "codebase:index_last:"
_INFLIGHT_PREFIX = "codebase:index_inflight:"  # sorted set of a source's marked Chroma writes, scored by expiry (ms)

_running: dict[str, str] = {}  # source key -> task_id
#: Claims taken while Redis was unavailable: this process alone owns them, so they are checked here, not failed closed.
_local_only: dict[str, str] = {}  # source key -> task_id
_local_tasks: dict[str, asyncio.Task] = {}  # task_id -> its task, this process only
_keepalives: dict[str, asyncio.Task] = {}

# KEYS = claim, last owner; ARGV = task id, claim TTL, last-owner TTL. 1 = renewed, 2 = lapsed and taken again
# (its own last-owner mark is still there: nobody claimed it since), 0 = another task holds it or held it since, or
# the mark is gone: this run is superseded and is never revived.
_REFRESH_OR_REVIVE = """
local holder = redis.call('get', KEYS[1])
if holder == ARGV[1] then
  redis.call('expire', KEYS[1], ARGV[2])
  redis.call('set', KEYS[2], ARGV[1], 'EX', ARGV[3])
  return 1
end
if holder then return 0 end
if redis.call('get', KEYS[2]) ~= ARGV[1] then return 0 end
redis.call('set', KEYS[1], ARGV[1], 'EX', ARGV[2])
redis.call('set', KEYS[2], ARGV[1], 'EX', ARGV[3])
return 2
"""
# KEYS = claim, last owner, in-flight writes; ARGV = task id, claim TTL, last-owner TTL. The claim and its last owner
# are one script, so a claimer that pauses between them cannot overwrite a later owner's mark (#22435). The claim is
# also refused while a former holder still has a marked Chroma write in flight (``index_fence.InflightWrite``): that
# write was registered atomically with its owner check, so it cannot land beside the new owner's. 1 = claimed,
# 0 = held by another, -1 = free but a former holder's write is still in flight.
_ACQUIRE_RUN = """
if redis.call('exists', KEYS[1]) == 1 then return 0 end
local t = redis.call('time')
redis.call('zremrangebyscore', KEYS[3], '-inf', t[1] * 1000 + math.floor(t[2] / 1000))
if redis.call('zcard', KEYS[3]) > 0 then return -1 end
redis.call('set', KEYS[1], ARGV[1], 'EX', ARGV[2])
redis.call('set', KEYS[2], ARGV[1], 'EX', ARGV[3])
return 1
"""
# The write boundary's check as a script prefix (KEYS = claim, last owner; ARGV[1] = task id): a body appended to
# it runs only while this task owns the source, atomically with the check; false (nil) = not the owner. The
# body reads its own keys as K[i] and arguments as A[i].
OWNER_GUARD_LUA = """
local holder = redis.call('get', KEYS[1])
if holder then
  if holder ~= ARGV[1] then return false end
elseif redis.call('get', KEYS[2]) ~= ARGV[1] then return false end
local K, A = {unpack(KEYS, 3)}, {unpack(ARGV, 2)}
"""


def source_key(source_id: str | None, root_path: str | None) -> str:
    """The identity an index request dedups on: the source id, else the root path (default: the project root)."""
    if not source_id:  # no source named (dev mode): the resolved root is the identity, still one claim per root
        return f"path:{root_path or PATH.PROJECT_ROOT}"
    return f"source:{source_id}"


def owner_keys(key: str) -> list[str]:
    """The two Redis keys ``OWNER_GUARD_LUA`` reads for a source: its claim and its last owner."""
    return [f"{_RUN_PREFIX}{key}", f"{_LAST_PREFIX}{key}"]


def inflight_key(key: str) -> str:
    """The Redis sorted set holding the marks of a source's in-flight Chroma writes (``index_fence.InflightWrite``)."""
    return f"{_INFLIGHT_PREFIX}{key}"


async def claim_redis(key: str):
    """The Redis client the claim on ``key`` lives in (None when unavailable)."""
    return await _redis(key)


UNREADABLE = object()  # a claim read that could not be made: not the same answer as "no holder" (None)


async def run_claim_holder(key: str):
    """The task the run claim on ``key`` names: None = no claim, ``UNREADABLE`` = no Redis or the read failed."""
    redis = await _redis(key)
    if redis is None:
        return UNREADABLE
    try:
        return _decode(await redis.get(f"{_RUN_PREFIX}{key}"))
    except Exception as exc:
        _warn_per_process(key, exc)
        return UNREADABLE


def holds_local_claim(key: str, task_id: str) -> bool:
    """Whether ``task_id`` holds ``key`` by a claim taken without Redis (process-local, nothing shared to mark)."""
    return _local_only.get(key) == task_id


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
    holder = await run_claim_holder(key)
    return None if holder is UNREADABLE else holder


async def live_task_for(key: str):
    """``running_task_for`` from one claim read: ``UNREADABLE`` when the claim cannot be read, else the live task."""
    holder = _running.get(key) or await run_claim_holder(key)
    if holder is None or holder is UNREADABLE:
        return holder
    if await _is_live(holder):
        return holder
    logger.warning("Index claim on %s names task %s, which is not running: releasing it", key, holder)
    await release_run(key, holder)
    return None


async def running_task_for(key: str) -> str | None:
    """The live task running this source, in this process or any other worker, else None.

    A holder whose task is gone (crash, restart) is released here and does not count.
    """
    live = await live_task_for(key)
    return None if live is UNREADABLE else live


async def peek_running_task(key: str) -> str | None:
    """The live task running this source, like ``running_task_for`` but read-only: a dead holder's claim is left alone.

    For status polls (GET): only a claimer, which goes through ``running_task_for``, may release a claim.
    """
    holder = _running.get(key) or await _redis_holder(key)
    if holder is not None and await _is_live(holder):
        return holder
    return None


async def _acquire(redis, key: str, task_id: str):
    return await redis.eval(
        _ACQUIRE_RUN, 3, *owner_keys(key), inflight_key(key), task_id, INDEX_CLAIM_TTL_S, INDEX_LAST_OWNER_TTL_S
    )


async def _backoff() -> None:
    """The pause between the two acquire attempts (``INDEX_CONTENDED_RETRY_S``)."""
    await asyncio.sleep(INDEX_CONTENDED_RETRY_S)


async def _acquire_outcome(key: str, task_id: str, won, *, retried: bool) -> bool:
    """What the acquire script's answer means: True = this task holds the claim, False = it does not."""
    if won == -1:
        logger.warning("Index claim on %s by task %s refused: a former holder's write is in flight", key, task_id)
        return False
    # Own-claim recovery follows an exception on attempt 1 only: a reply lost on attempt 2 reads as CONTENDED.
    if not won and retried and await _redis_holder(key) == task_id:
        return True  # an earlier attempt was applied but its reply lost: the claim already names this (unique) task
    return bool(won)


async def _try_set(key: str, task_id: str) -> bool | str | None:
    """Claim the source and record its last owner in one script.

    True = won, False = held, None = Redis is disabled by config (the only case that may claim locally). With Redis
    enabled, no client (breaker open, unreachable) or an acquire that fails twice is ``CONTENDED``: the source may
    be held by a worker this one cannot see, so the request is refused and retried, never given a process-local
    claim (#22435).
    """
    redis = await _redis(key)
    if redis is None:
        return None if not config.redis.enabled else CONTENDED
    failure: Exception | None = None
    for attempt in (1, 2):
        if attempt == 2:
            await _backoff()  # a brief backoff: an immediate retry meets the same blip
        try:
            won = await _acquire(redis, key, task_id)
        except Exception as exc:
            failure = exc
            logger.debug("Index claim on %s by task %s: acquire attempt %d failed: %s", key, task_id, attempt, exc)
            continue
        return await _acquire_outcome(key, task_id, won, retried=failure is not None)
    logger.warning(
        "Index claim on %s by task %s refused: Redis could not answer the acquire twice (last error: %s)",
        key, task_id, failure,
    )  # fmt: skip
    return CONTENDED


async def claim_run(key: str, task_id: str) -> str | None:
    """Atomically claim the right to run this source. None = claimed, else the holder's task id (or CONTENDED).

    The process-local claim stands in only when Redis is disabled by config; a SET that Redis answered
    with "no", or could not answer, never becomes a claim, however often it is retried.
    """
    for _ in range(2):  # a holder that expired between the failed SET and the read gets one retry
        if holder := await running_task_for(key):
            return holder
        won = await _try_set(key, task_id)
        if won == CONTENDED:
            return CONTENDED
        if won is not False:
            _running[key] = task_id
            if won is None:
                _local_only[key] = task_id
            return None
    return await _redis_holder(key) or CONTENDED


async def _stamp_beat(redis, task_id: str) -> None:
    await redis.set(f"{_BEAT_PREFIX}{task_id}", "1", ex=INDEX_CLAIM_TTL_S)


def _warn_unverifiable(key: str, task_id: str, reason: object) -> None:
    """The one place an unreadable claim is reported on the write side: it fails closed (#22435)."""
    logger.warning(
        "Index ownership of %s by task %s cannot be confirmed (%s): failing closed, the run stops writing",
        key,
        task_id,
        reason,
    )


def _now() -> float:
    return time.monotonic()


async def _renew(redis, key: str, task_id: str) -> bool:
    """Run the renewal script and stamp the beat after it: a lost claim never looks alive. False = superseded."""
    state = await redis.eval(
        _REFRESH_OR_REVIVE, 2, *owner_keys(key), task_id, INDEX_CLAIM_TTL_S, INDEX_LAST_OWNER_TTL_S
    )
    if not state:
        logger.warning(
            "Index claim on %s lost: task %s is stopped, %s holds it", key, task_id, await _redis_holder(key)
        )
        return False
    await _stamp_beat(redis, task_id)
    if state == 2:
        logger.warning("Index claim on %s had expired: re-claimed by task %s", key, task_id)
    return True


async def refresh_run(key: str, task_id: str) -> bool | None:
    """Extend this job's claim, then stamp its sign of life. True = renewed, False = superseded, None = unverifiable.

    Superseded (the script answered 0) is final: another task holds the source or held it since, and this run is
    never revived. Unverifiable (no Redis client, or the call raised) says nothing about the claim: the caller
    keeps the run and tries again at the next beat (``_renewal_outcome``); the write side stays fail-closed per
    write (``holds_run``, ``index_fence.InflightWrite``). A claim that lapsed is taken again only when no other
    task claimed the source since (#22435). The task state in Redis is never written here: the worker owns it.
    """
    if _local_only.get(key) == task_id:
        return True  # claimed without Redis: process-local ownership, nothing shared to confirm
    redis = await _redis(key)
    if redis is None:
        logger.warning("Index claim on %s by task %s cannot be renewed (no Redis client): retrying", key, task_id)
        return None
    try:
        return await _renew(redis, key, task_id)
    except Exception as exc:
        logger.warning("Index claim on %s by task %s cannot be renewed (%s): retrying", key, task_id, exc)
        return None


async def run_ownership(key: str, task_id: str) -> bool | None:
    """Fencing check: True = this task may write for this source, False = it may not, None = Redis cannot say (#22435).

    Read-only, so it never touches the new owner's state. False when another task holds the claim, and also
    when the claim is empty and the last-owner mark is not this task's: a later task may have claimed it, finished
    and released it, and an empty claim (or a mark that expired) must not authorise the older run to overwrite its
    results. A claim that lapsed with its own mark still in place is not a loss: nobody else is writing, and the
    job's keepalive re-claims it or cancels the job. An unreachable Redis is None: ownership cannot be confirmed,
    and a run cut off from Redis but not from Chroma must not write beside the worker that claims the source next.
    """
    if _local_only.get(key) == task_id:
        return True  # claimed without Redis: process-local ownership, nothing shared to confirm
    redis = await _redis(key)
    if redis is None:
        _warn_unverifiable(key, task_id, "no Redis client")
        return None
    try:
        holder = _decode(await redis.get(f"{_RUN_PREFIX}{key}"))
        if holder is not None:
            return holder == task_id
        return _decode(await redis.get(f"{_LAST_PREFIX}{key}")) == task_id
    except Exception as exc:
        _warn_unverifiable(key, task_id, exc)
        return None


async def holds_run(key: str, task_id: str) -> bool:
    """Whether this task may still write for this source: False also when that cannot be confirmed (fail closed)."""
    return await run_ownership(key, task_id) is True


async def _renewal_outcome(key: str, task_id: str, confirmed_at: float) -> tuple[bool, float]:
    """One beat: (keep running, time of the last confirmed renewal).

    Superseded stops the run at once. Unverifiable keeps it until one beat (KEEPALIVE_INTERVAL_S) short of
    INDEX_CLAIM_TTL_S has passed since the last confirmed renewal, so it is cancelled before the claim lapses
    server-side and another worker can hold the source.
    """
    renewed = await refresh_run(key, task_id)
    if renewed is not None:
        return renewed, _now() if renewed else confirmed_at
    if _now() - confirmed_at >= INDEX_CLAIM_TTL_S - KEEPALIVE_INTERVAL_S:  # cancel before the lapse, not a beat after
        logger.warning(
            "Index claim on %s by task %s unconfirmed for %s s of a %s s TTL: stopping the run before it lapses",
            key, task_id, _now() - confirmed_at, INDEX_CLAIM_TTL_S,
        )  # fmt: skip
        return False, confirmed_at
    return True, confirmed_at


def start_keepalive(key: str, task_id: str, task: asyncio.Task) -> None:
    """While ``task`` runs, renew its claim every ``KEEPALIVE_INTERVAL_S``; a job that lost its claim is cancelled.

    A superseded job, or one whose claim went unconfirmed for the claim TTL, is cancelled; a single failed
    renewal is retried at the next beat. Cancelling the task kills and reaps its worker subprocess, so two
    workers never index one source at once.
    """
    _local_tasks[task_id] = task

    async def _beat() -> None:
        confirmed_at = _now()  # the claim was won or re-read just before the job started
        while not task.done():
            await asyncio.sleep(KEEPALIVE_INTERVAL_S)
            if task.done():
                return
            keep, confirmed_at = await _renewal_outcome(key, task_id, confirmed_at)
            if not keep:
                task.cancel()
                return

    _keepalives[task_id] = asyncio.get_running_loop().create_task(_beat())


async def release_run(key: str, task_id: str) -> None:
    """Release this source's run claim if ``task_id`` still holds it."""
    if _running.get(key) == task_id:
        del _running[key]
    if _local_only.get(key) == task_id:
        del _local_only[key]
    _local_tasks.pop(task_id, None)
    if beat := _keepalives.pop(task_id, None):
        beat.cancel()
    redis = await _redis(key)
    if redis is None:
        return
    try:
        await delete_if_value(redis, f"{_RUN_PREFIX}{key}", task_id)  # a late release must not free a newer claim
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


async def claim_admission(key: str) -> str | None:
    """Take this source's admission mark: a token to release with, or None when another worker holds it.

    One decision per source (#22435): a request that starts the source and a request that queues it both
    decide under this mark (an owner-checked SET NX with a short TTL), so one cannot start the source
    while the other is still appending it to the queue. A held mark is never deleted by anyone but its
    owner (it expires by itself if its owner died); the request that finds it held answers as contended.
    """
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
    """Clear the admission mark of this source if ``token`` still owns it (its decision is made and written)."""
    redis = await _redis(key)
    if redis is None:
        return
    try:
        await delete_if_value(redis, f"{_QUEUED_PREFIX}{key}", token)
    except Exception as exc:
        logger.warning("Index queue mark release failed for %s (TTL expires it): %s", key, exc)


async def _local_entry_is_live(entry: dict) -> bool:
    """Whether a local queue entry is still queued: Redis holds it, or Redis never could (a ``local_only`` entry).

    Another worker may have consumed a recovered entry already (its LREM won), leaving this copy stale: the drain
    would discard it, so it must not answer a new request as "queued" (#22435).
    """
    if entry.get(LOCAL_ONLY):
        return True
    from .progress_tracker import _queue_entry_in_redis  # noqa: PLC0415 (progress_tracker imports this module)

    held = await _queue_entry_in_redis(entry)
    if held is None:
        logger.warning("Queued index entry for %s cannot be checked against Redis: kept as local", entry_key(entry))
        return True
    return held


async def find_queued(key: str, queue: Iterable[dict]) -> int | None:
    """The position of this source in this process's queue (live entries only), else in the shared one, else None."""
    for position, entry in enumerate(queue, start=1):
        if entry_key(entry) == key and await _local_entry_is_live(entry):
            return position
    return await _shared_position(key)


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
