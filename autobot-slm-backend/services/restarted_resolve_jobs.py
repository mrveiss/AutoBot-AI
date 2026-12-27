# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Component-resolve jobs whose last step restarts the SLM backend itself (#24021).

That restart ends the process that runs the job. The row is saved just before it, still ``running``, and the next start
reads it here to check the services and give the job its final state.
"""

from __future__ import annotations

import asyncio
import functools
from typing import Any, Awaitable, Callable, List, Tuple

from sqlalchemy import select

from models.database import ComponentSyncJob

#: Message of a job whose next step ends this process; the next start finishes such a job instead of repeating it.
OWN_RESTART_AHEAD = "restarting the SLM backend; the result follows"

#: Held from a resync's first change until its check is over. Every resync may write ``autobot_shared``, and a second
#: one of the same component would lose its files when the first rolls back, so they take turns, whatever they sync.
RESOLVE_TURN = asyncio.Lock()


def in_resolve_turn(job: Callable[..., Awaitable[None]]) -> Callable[..., Awaitable[None]]:
    """*job*, started only once no other resync is under way."""

    @functools.wraps(job)
    async def _in_turn(*args: Any, **options: Any) -> None:
        async with RESOLVE_TURN:
            await job(*args, **options)

    return _in_turn


async def save_job_before_own_restart(job_id: str, deps_changed: bool, steps: List[str]) -> None:
    """Keep the job's step log for the next start."""
    from services.database import db_service

    async with db_service.session() as db:
        result = await db.execute(select(ComponentSyncJob).where(ComponentSyncJob.job_id == job_id))
        job_row = result.scalar_one_or_none()
        if job_row:
            job_row.message = OWN_RESTART_AHEAD
            job_row.deps_changed = deps_changed
            job_row.post_steps = "\n".join(steps)
            await db.commit()


async def jobs_behind_own_restart() -> List[Tuple[str, str, bool, List[str]]]:
    """(job id, component, deps_changed, step log) of each job the restart that began this process interrupted."""
    from services.database import db_service

    async with db_service.session() as db:
        result = await db.execute(select(ComponentSyncJob).where(ComponentSyncJob.status == "running"))
        return [
            (job.job_id, job.component, bool(job.deps_changed), (job.post_steps or "").split("\n"))
            for job in result.scalars().all()
            if job.message == OWN_RESTART_AHEAD
        ]
