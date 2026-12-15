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
touches the new owner's state. Accepted: the check precedes the write, so a write
already in flight at the moment of takeover can still land (check-then-write window).
"""

from contextvars import ContextVar

from api.codebase_analytics.index_dedup import holds_run, source_key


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
