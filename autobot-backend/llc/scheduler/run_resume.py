# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Resume of a rate-limited heartbeat run (#21433)."""

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.enums import LLCRunStatus
from ..models.heartbeat_run import LLCHeartbeatRun


async def requeue_run_for_resume(session: AsyncSession, run: LLCHeartbeatRun) -> dict:
    """Reset a rate-limited run to QUEUED and return its preserved context snapshot."""
    context = run.context_snapshot or {}
    await session.execute(
        update(LLCHeartbeatRun)
        .where(LLCHeartbeatRun.id == run.id)
        .values(status=LLCRunStatus.QUEUED.value, retry_after=None)
    )
    return context
