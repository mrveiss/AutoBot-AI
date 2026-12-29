# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Entries of the document sync queue that a worker has taken (#24148).

``doc_sync:queue:in_work`` is a zset: entry ID -> the time until which its worker holds it. The worker
moves that time on while it works. When the process ends, nobody does, and the entry is returned to the
queue by whichever worker looks next.

Every change of an entry's status changes its hash and the zsets in one transaction. So an entry with
status ``processing`` that this zset does not name, or with status ``pending`` that the queue does not
name, was left so by a version from before that; the look at a worker's start finds both.

This is the state of a queue item, not a claim on a resource (``docs/developer/AGENT_COORDINATION.md``):
nobody asks for an entry by name, and nobody is refused one.
"""

from __future__ import annotations

import asyncio
import functools
import threading
import time
import uuid
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, List

from autobot_shared.env_registry_knowledge import DOC_SYNC_LEASE_BOUNDS_S, DOC_SYNC_LEASE_DEFAULT_S
from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.poll_loop_scheduler import honour_pending_cancellation
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.security.failure_description import describe_failure
from services.knowledge.sync_queue_entry import (
    ENTRY_KEY_PREFIX,
    SyncQueueEntry,
    SyncStatus,
    queue_score,
    readable,
    sync_entry_key,
)

logger = get_logger(__name__)

PENDING_KEY = "doc_sync:queue:pending"
IN_WORK_KEY = "doc_sync:queue:in_work"
FAILED_KEY = "doc_sync:queue:failed"

_UNFINISHED = (SyncStatus.PENDING.value, SyncStatus.PROCESSING.value)

#: Seconds an entry stays with its worker without a sign of life. Moved on three times within that span.
LEASE_S = env_int_clamped("AUTOBOT_DOC_SYNC_LEASE_S", DOC_SYNC_LEASE_DEFAULT_S, *DOC_SYNC_LEASE_BOUNDS_S)


#: Set for the work under a claim: asks whether the claim is still in force, moving the entry's time on.
_STILL_HELD: ContextVar[Callable[[], Awaitable[bool]] | None] = ContextVar("doc_sync_still_held", default=None)
#: Set for the same work, and copied into its threads: set once the work is to write nothing more.
_STOPPED: ContextVar[threading.Event | None] = ContextVar("doc_sync_writes_stopped", default=None)


class ClaimLost(Exception):
    """Another worker has or had the entry; the work under this claim was stopped."""


def lease_end() -> float:
    return time.time() + LEASE_S


def _hold(pipe: Any, entry: SyncQueueEntry) -> None:
    """The entry is in work from now on, under a claim of its own."""
    entry.status, entry.claim = SyncStatus.PROCESSING, uuid.uuid4().hex
    entry.updated_at = datetime.now(tz=timezone.utc).isoformat()
    pipe.zadd(IN_WORK_KEY, {entry.id: lease_end()})
    pipe.hset(sync_entry_key(entry.id), mapping=entry.to_redis_mapping())


def _set_aside(pipe: Any, entry_id: str) -> None:
    """What is stored under the ID is no entry: it counts as failed and holds up nothing behind it."""
    pipe.zrem(PENDING_KEY, entry_id)
    pipe.zrem(IN_WORK_KEY, entry_id)
    pipe.zadd(FAILED_KEY, {entry_id: time.time()})


async def take(redis: Any, entry_id: str) -> SyncQueueEntry | None:
    """Take a pending entry; None when another worker was first or no entry is stored under the ID.

    Two workers may see the same ID. Both change the entry's hash, so the second one's transaction starts
    again and finds the entry taken (#5079).
    """
    key = sync_entry_key(entry_id)

    async def _step(pipe: Any) -> SyncQueueEntry | None:
        raw = await pipe.hgetall(key)
        entry = readable(raw, entry_id)
        pipe.multi()
        if raw and entry is None:
            _set_aside(pipe, entry_id)
            return None
        pipe.zrem(PENDING_KEY, entry_id)
        if entry is None or entry.status != SyncStatus.PENDING:
            return None
        _hold(pipe, entry)
        return entry

    return await redis.transaction(_step, key, value_from_callable=True)


async def is_held(pipe: Any, entry_id: str, claim: str | None) -> bool:
    """Whether the entry is still in work under *claim*. None, for a caller outside the worker loop, asks nothing."""
    if claim is None:
        return True
    entry = readable(await pipe.hgetall(sync_entry_key(entry_id)), entry_id)
    return entry is not None and entry.status == SyncStatus.PROCESSING and entry.claim == claim


async def extend(redis: Any, entry: SyncQueueEntry) -> bool:
    """Move the entry's time on; False, and nothing changes, when it is no longer in work under its claim."""

    async def _step(pipe: Any) -> bool:
        held = await is_held(pipe, entry.id, entry.claim)
        pipe.multi()
        if held:
            pipe.zadd(IN_WORK_KEY, {entry.id: lease_end()})
        return held

    return await redis.transaction(_step, sync_entry_key(entry.id), value_from_callable=True)


async def _keep(redis: Any, entry: SyncQueueEntry) -> None:
    held = True
    while held:
        await asyncio.sleep(LEASE_S / 3)
        try:
            held = await extend(redis, entry)
        except Exception as exc:  # noqa: BLE001 - the next round tries again
            logger.warning("sync entry %s: its time in work was not extended: %s", entry.id, describe_failure(exc))
        honour_pending_cancellation()


async def raise_if_claim_lost() -> None:
    """For the work under :func:`run_while_held`, before each write: stop once the entry is no longer this worker's.

    It asks Redis each time, so a worker that stood still learns of it before it writes. The cancel passes the
    ``except Exception`` arms of the indexer. Outside such work it does nothing.
    """
    still_held = _STILL_HELD.get()
    if still_held is not None and not await still_held():
        raise asyncio.CancelledError("the claim on the sync entry is lost")


def raise_if_writes_stopped() -> None:
    """:func:`raise_if_claim_lost` for a thread, before each write of its own; cancelling the work does not end it.

    It asks nothing of Redis: the work's owner says so once it has given the work up.
    """
    stopped = _STOPPED.get()
    if stopped is not None and stopped.is_set():
        raise asyncio.CancelledError("the claim on the sync entry is lost")


async def run_while_held(redis: Any, entry: SyncQueueEntry, work: Callable[[], Awaitable[None]]) -> None:
    """Run *work* under the entry's claim, moving its time on meanwhile.

    Raises :class:`ClaimLost`, with *work* cancelled and ended, once the entry is no longer held under the claim
    (#24247).
    """
    stopped = threading.Event()
    held_token, stop_token = _STILL_HELD.set(functools.partial(extend, redis, entry)), _STOPPED.set(stopped)
    try:
        working = asyncio.ensure_future(work())  # the task keeps a copy of the context
    finally:
        _STILL_HELD.reset(held_token)
        _STOPPED.reset(stop_token)
    keeping = asyncio.create_task(_keep(redis, entry))
    try:
        await asyncio.wait({working, keeping}, return_when=asyncio.FIRST_COMPLETED)
        if not working.done() or (working.cancelled() and not await extend(redis, entry)):
            raise ClaimLost(entry.id)
        working.result()
    finally:
        stopped.set()  # a thread of the work may still run
        working.cancel()
        keeping.cancel()
        await asyncio.gather(working, keeping, return_exceptions=True)


async def to_judge(redis: Any, every_entry: bool = False) -> List[str]:
    """The IDs in work whose time has passed; with *every_entry* also each entry that is not finished."""
    ids = [decode_redis_value(i) for i in await redis.zrangebyscore(IN_WORK_KEY, "-inf", time.time())]
    if every_entry:
        async for key in redis.scan_iter(match=f"{ENTRY_KEY_PREFIX}*", count=500, _type="HASH"):
            if decode_redis_value(await redis.hget(key, "status")) in _UNFINISHED:
                ids.append(decode_redis_value(key).removeprefix(ENTRY_KEY_PREFIX))
    return list(dict.fromkeys(ids))


async def take_over(redis: Any, entry_id: str) -> SyncQueueEntry | None:
    """Take an entry whose worker is gone, under a claim of the caller's; None for any other entry.

    All of it is judged in the transaction that takes it: an entry that ended, or whose worker moved its
    time on after :func:`to_judge`, is left alone. Two lists are put right on the way: one that names an
    entry in work that is not, and a queue that does not name an entry that waits.
    """
    key = sync_entry_key(entry_id)

    async def _step(pipe: Any) -> SyncQueueEntry | None:
        raw = await pipe.hgetall(key)
        entry = readable(raw, entry_id)
        until, place = await pipe.zscore(IN_WORK_KEY, entry_id), await pipe.zscore(PENDING_KEY, entry_id)
        pipe.multi()
        if raw and entry is None:
            if until is not None or place is not None:
                _set_aside(pipe, entry_id)
            return None
        if entry is None or entry.status != SyncStatus.PROCESSING:
            pipe.zrem(IN_WORK_KEY, entry_id)
            if entry is not None and entry.status == SyncStatus.PENDING and place is None:
                pipe.zadd(PENDING_KEY, {entry_id: queue_score(entry.reason)})
            return None
        if until is not None and until > time.time():
            return None
        _hold(pipe, entry)
        return entry

    return await redis.transaction(_step, key, IN_WORK_KEY, value_from_callable=True)
