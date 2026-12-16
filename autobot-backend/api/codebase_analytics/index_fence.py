# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Lease fencing for the indexing worker (#22435).

The claim on a source (``index_dedup``) has a TTL. A supervisor that stalls past it
lets a second worker claim the source and start its own subprocess, so the first
subprocess must stop writing the moment it no longer holds the claim, without
waiting for its supervisor to notice. The worker binds a ``RunFence`` for its run
(``bind_run``) and every write path calls ``ensure_lease`` first; on loss it raises
``IndexLeaseLost``, which the run ends on as superseded (not failed) and never
touches the new owner's state. A write that is a Redis mutation in the claim's own database goes
through ``fenced_eval``, which checks the claim and mutates in one script, so no takeover can fall
between them; every other write is checked just before it is issued (``ensure_lease``), and one already
in flight at the moment of takeover can still land (check-then-write window) -- except a ChromaDB write, which
Chroma cannot make conditional: it goes through ``InflightWrite``, which marks it in Redis atomically with the
ownership check and keeps the mark until the write has settled, while ``claim_run`` refuses a new claim on the
source for as long as a mark is live. A replacement run therefore never starts writing beside a former holder's
outstanding request (storage-side barrier, since the store has no compare-and-set).
"""

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import Any

from api.codebase_analytics.index_dedup import (
    OWNER_GUARD_LUA,
    claim_redis,
    holds_local_claim,
    inflight_key,
    owner_keys,
    run_ownership,
    source_key,
)
from autobot_shared.env_registry_analytics import (
    CODEBASE_CACHE_DELETE_CHUNK_DEFAULT,
    CODEBASE_CACHE_DELETE_CHUNK_MAX,
    INDEX_WRITE_INFLIGHT_MAX_DEFAULT_S,
    INDEX_WRITE_INFLIGHT_MAX_MIN_S,
    INDEX_WRITE_INFLIGHT_TTL_DEFAULT_S,
)
from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from services.knowledge.code_graph_records import drained

logger = get_logger(__name__)

# Keys one guarded DEL script unpacks: Redis's Lua refuses to unpack about 8000 values, so a source with many cache
# keys is deleted in chunks, each atomic with the claim check.
CACHE_DELETE_CHUNK = env_int_clamped(
    "AUTOBOT_CODEBASE_CACHE_DELETE_CHUNK", CODEBASE_CACHE_DELETE_CHUNK_DEFAULT, 1, CODEBASE_CACHE_DELETE_CHUNK_MAX
)
# How long one in-flight write mark lives without a renewal; the writing run renews it every third of this.
INFLIGHT_TTL_S = env_int_clamped("AUTOBOT_CODEBASE_INDEX_WRITE_INFLIGHT_TTL_S", INDEX_WRITE_INFLIGHT_TTL_DEFAULT_S, 1)
# Longest a mark is renewed: a write hung past it stops holding the source (it may then land after a replacement
# claims -- the accepted residual, reported by a warning). Never below the TTL, so at least one renewal fits.
INFLIGHT_MAX_S = env_int_clamped(
    "AUTOBOT_CODEBASE_INDEX_WRITE_INFLIGHT_MAX_S",
    INDEX_WRITE_INFLIGHT_MAX_DEFAULT_S,
    max(INDEX_WRITE_INFLIGHT_MAX_MIN_S, INFLIGHT_TTL_S),
)
# KEYS (after the owner guard's K) = the source's in-flight set; ARGV (A) = member, TTL in ms. Scores are expiry
# times on Redis's own clock, so workers need no shared clock.
_MARK_BODY = """
local t = redis.call('time')
redis.call('zadd', K[1], t[1] * 1000 + math.floor(t[2] / 1000) + A[2], A[1])
redis.call('pexpire', K[1], A[2])
return 1
"""
_MARK_UNGUARDED = "local K, A = KEYS, ARGV\n" + _MARK_BODY  # a renewal: the write is in flight whoever owns the claim


class IndexLeaseLost(Exception):
    """Another run holds this source's claim: this run must stop writing."""


class IndexLeaseUnverifiable(IndexLeaseLost):
    """Redis could not confirm this run's ownership (or take its write mark): the write stops, no one took the source.

    A subclass, so every handler that lets ``IndexLeaseLost`` through lets this through too; the scanner ends such a
    run as failed, naming the infrastructure, where a confirmed takeover ends it as superseded.
    """


class RunFence:
    """One run's view of its lease on a source."""

    def __init__(self, source_id: str | None, root_path: str | None, task_id: str) -> None:
        self.key = source_key(source_id, root_path)
        self.task_id = task_id

    async def ensure(self) -> None:
        """Raise ``IndexLeaseLost`` unless this run still holds its claim."""
        owned = await run_ownership(self.key, self.task_id)
        if owned is None:
            raise IndexLeaseUnverifiable(self.key)
        if not owned:
            raise IndexLeaseLost(self.key)


_current: ContextVar[RunFence | None] = ContextVar("index_run_fence", default=None)


def bind_run(source_id: str | None, root_path: str | None, task_id: str) -> RunFence:
    """Fence every write made under this task's context (the worker process runs one run)."""
    fence = RunFence(source_id, root_path, task_id)
    _current.set(fence)
    return fence


async def ensure_lease() -> None:
    """The write boundary's check: a no-op outside an indexing run, ``IndexLeaseLost`` once the claim is lost."""
    if (fence := _current.get()) is not None:
        await fence.ensure()


async def fenced_eval(redis_client, body: str, keys: list[str], args: list | None = None, *, sync_client: bool = False):
    """Run Lua ``body`` (its keys as ``K[i]``, its arguments as ``A[i]``) while this run still owns its claim.

    The ownership check and the body are one script, so a takeover cannot fall between them; ``redis_client``
    must be in the claim's Redis database (analytics). Raises ``IndexLeaseLost`` instead of running the body
    once the claim is lost; outside an indexing run the body runs unguarded. ``sync_client`` is for a
    blocking client, run off the event loop.
    """
    fence, args = _current.get(), list(args or [])
    if fence is None:
        script, claim_keys, owner = "local K, A = KEYS, ARGV\n" + body, [], []
    else:
        script, claim_keys, owner = OWNER_GUARD_LUA + body, owner_keys(fence.key), [fence.task_id]
    call = (script, len(claim_keys) + len(keys), *claim_keys, *keys, *owner, *args)
    result = await asyncio.to_thread(redis_client.eval, *call) if sync_client else await redis_client.eval(*call)
    if fence is not None and result is None:
        raise IndexLeaseLost(fence.key)
    return result


async def fenced_delete(redis_client, names: list[str]) -> int:
    """DEL ``names`` only while this run owns its claim, atomically with the check (``IndexLeaseLost`` otherwise).

    The keys go in chunks of ``CACHE_DELETE_CHUNK``: each chunk is one guarded script, and a claim lost between
    chunks raises before the next one, so the remaining keys are left to the new owner.
    """
    body = "local n = 0 for i = 1, #K do n = n + redis.call('del', K[i]) end return n"
    deleted = 0
    for start in range(0, len(names), CACHE_DELETE_CHUNK):
        deleted += await fenced_eval(redis_client, body, names[start : start + CACHE_DELETE_CHUNK])
    return deleted


async def fenced_set(redis_client, name: str, value: str, *, sync_client: bool = False):
    """SET ``name`` only while this run owns its claim, atomically with the check (``IndexLeaseLost`` otherwise)."""
    return await fenced_eval(
        redis_client, "return redis.call('set', K[1], A[1])", [name], [value], sync_client=sync_client
    )


class InflightWrite:
    """Async context manager around ONE ChromaDB mutation of a run that holds the claim on ``key``.

    Entering marks the write in flight in the same script as the ownership check (``OWNER_GUARD_LUA``), so either
    the run still owns the source and the mark exists before the write starts, or ``lost`` is raised and nothing
    is written. The mark is renewed while the write runs and removed when it settles; ``claim_run`` refuses a new
    claim while any mark is live, so a replacement cannot start before this write has landed (or its process died,
    when the mark lapses with it). Renewal stops after ``INFLIGHT_MAX_S`` so a hung write cannot refuse the source for
    ever: a write still running past that may land after a replacement claims (accepted residual, warned about).
    With no Redis the claim is process-local and there is nothing shared to mark.
    """

    def __init__(self, key: str, task_id: str, lost: type[Exception] = IndexLeaseLost) -> None:
        self.key, self.task_id, self._lost = key, task_id, lost
        self._member = f"{task_id}:{uuid.uuid4().hex}"
        self._redis: Any = None
        self._renewer: asyncio.Task | None = None

    async def __aenter__(self) -> "InflightWrite":
        if holds_local_claim(self.key, self.task_id):
            return self
        self._redis = await claim_redis(self.key)
        if self._redis is None:
            raise self._refuse("Redis is unavailable, ownership cannot be confirmed", confirmed=False)
        try:
            marked = await self._redis.eval(OWNER_GUARD_LUA + _MARK_BODY, 3, *owner_keys(self.key), *self._mark_args())
        except Exception as exc:
            raise self._refuse(f"the write could not be marked ({exc})", confirmed=False) from exc
        if marked is None:
            raise self._refuse("the claim was lost")
        self._renewer = asyncio.ensure_future(self._renew())
        return self

    def _mark_args(self) -> tuple:
        return (inflight_key(self.key), self.task_id, self._member, INFLIGHT_TTL_S * 1000)

    def _refuse(self, reason: str, *, confirmed: bool = True) -> Exception:
        """The error that stops the write: a confirmed rejection is ``lost``; an unanswered Redis is distinct."""
        logger.warning("Chroma write of task %s on %s refused: %s", self.task_id, self.key, reason)
        if confirmed or self._lost is not IndexLeaseLost:
            return self._lost(self.key)
        return IndexLeaseUnverifiable(self.key)

    async def _renew(self) -> None:
        """Keep the mark live while the write runs, up to ``INFLIGHT_MAX_S`` (a loop stalled past the TTL is a gap).

        The cap is checked after each sleep, so a hung write's mark lives at most about
        ``INFLIGHT_MAX_S + INFLIGHT_TTL_S / 3 + INFLIGHT_TTL_S`` (plus one renewal's Redis latency) before it lapses.
        """
        key, member, ttl, started = inflight_key(self.key), self._member, INFLIGHT_TTL_S * 1000, time.monotonic()
        while True:
            await asyncio.sleep(INFLIGHT_TTL_S / 3)
            if (age := time.monotonic() - started) >= INFLIGHT_MAX_S:
                logger.warning(
                    "Chroma write of task %s on %s still running after %.0fs: its in-flight mark is no longer "
                    "renewed and lapses, so a replacement run may claim the source beside it",
                    self.task_id, self.key, age,
                )  # fmt: skip
                return
            try:
                await self._redis.eval(_MARK_UNGUARDED, 1, key, member, ttl)
            except Exception as exc:
                logger.warning("Renewing the in-flight mark of task %s on %s failed: %s", self.task_id, self.key, exc)

    async def __aexit__(self, *_exc) -> None:
        if self._renewer is None:
            return
        cleanup, cancelled = asyncio.ensure_future(self._unmark()), False
        while not cleanup.done():  # a further cancel never abandons the zrem: it is re-raised once the cleanup is done
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                cancelled = True
            except Exception:
                if cancelled:  # the cancel outranks a cleanup error, which is logged instead of replacing it
                    logger.warning("In-flight cleanup of task %s on %s failed", self.task_id, self.key, exc_info=True)
                    raise asyncio.CancelledError
                raise
        if cancelled:
            raise asyncio.CancelledError

    async def _unmark(self) -> None:
        self._renewer.cancel()
        await asyncio.gather(self._renewer, return_exceptions=True)
        try:
            await self._redis.zrem(inflight_key(self.key), self._member)
        except Exception as exc:
            logger.warning(
                "Removing the in-flight mark of task %s on %s failed (it lapses in %ss): %s",
                self.task_id, self.key, INFLIGHT_TTL_S, exc,
            )  # fmt: skip


async def fenced_write(call: Callable[[], Awaitable[Any]]) -> Any:
    """Run one ChromaDB mutation ``call()`` marked in flight while this run owns its claim (``IndexLeaseLost`` if not).

    Outside an indexing run it is just ``call()``. The mutation is drained if the caller is cancelled, so the mark
    outlives the write thread, not only the caller's await.
    """
    if (fence := _current.get()) is None:
        return await call()
    async with InflightWrite(fence.key, fence.task_id):
        return await drained(call())
