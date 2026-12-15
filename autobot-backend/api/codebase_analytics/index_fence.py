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
in flight at the moment of takeover can still land (check-then-write window).
"""

import asyncio
from contextvars import ContextVar

from api.codebase_analytics.index_dedup import OWNER_GUARD_LUA, holds_run, owner_keys, source_key
from autobot_shared.env_registry_analytics import CODEBASE_CACHE_DELETE_CHUNK_DEFAULT, CODEBASE_CACHE_DELETE_CHUNK_MAX
from autobot_shared.env_utils import env_int_clamped

# Keys one guarded DEL script unpacks: Redis's Lua refuses to unpack about 8000 values, so a source with many cache
# keys is deleted in chunks, each atomic with the claim check.
CACHE_DELETE_CHUNK = env_int_clamped(
    "AUTOBOT_CODEBASE_CACHE_DELETE_CHUNK", CODEBASE_CACHE_DELETE_CHUNK_DEFAULT, 1, CODEBASE_CACHE_DELETE_CHUNK_MAX
)


class IndexLeaseLost(Exception):
    """Another run holds this source's claim: this run must stop writing."""


class RunFence:
    """One run's view of its lease on a source."""

    def __init__(self, source_id: str | None, root_path: str | None, task_id: str) -> None:
        self.key = source_key(source_id, root_path)
        self.task_id = task_id

    async def ensure(self) -> None:
        """Raise ``IndexLeaseLost`` unless this run still holds its claim."""
        if not await holds_run(self.key, self.task_id):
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
