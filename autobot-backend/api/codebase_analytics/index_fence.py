# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Lease fencing for the indexing worker (#22435).

The claim on a source (``index_dedup``) has a TTL. A supervisor that stalls past it
lets a second worker claim the source and start its own subprocess, so the first
subprocess must stop writing the moment it no longer holds the claim, without
waiting for its supervisor to notice. The worker checks ``holds_run`` before each
write batch; on loss it raises ``RunSuperseded``, which the run ends on as
superseded (not failed) and never touches the new owner's state.
"""

from api.codebase_analytics.index_dedup import holds_run, source_key


class RunSuperseded(Exception):
    """Another run holds this source's claim: this run must stop writing."""


class RunFence:
    """One run's view of its lease on a source."""

    def __init__(self, source_id: str | None, root_path: str | None, task_id: str) -> None:
        self.key = source_key(source_id, root_path)
        self.task_id = task_id

    async def ensure(self) -> None:
        """Raise ``RunSuperseded`` unless this run still holds its claim."""
        if not await holds_run(self.key, self.task_id):
            raise RunSuperseded(self.key)


class FencedCollection:
    """A vector collection whose every write first checks the lease; reads pass through."""

    _WRITES = frozenset({"add", "upsert", "update", "delete"})

    def __init__(self, collection, fence: RunFence) -> None:
        self._collection = collection
        self._fence = fence

    def __getattr__(self, name: str):
        attr = getattr(self._collection, name)
        if name not in self._WRITES:
            return attr

        async def _fenced(*args, **kwargs):
            await self._fence.ensure()
            return await attr(*args, **kwargs)

        return _fenced
