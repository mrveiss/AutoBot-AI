# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Fleet sync concurrency guard (Issue #1979).

Provides the shared asyncio lock and guard function used by both the
API layer (code_sync.py) and the background schedule executor
(schedule_executor.py) to prevent overlapping fleet sync jobs.

The lock and guard live here — in the services layer — so both callers
can import them without creating a circular dependency.
"""

import asyncio
from collections.abc import Mapping
from datetime import datetime, timezone

from fastapi import HTTPException, status
from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.job_liveness import JOB_SILENCE_LIMIT_SECONDS, shows_no_sign_of_life
from autobot_shared.logging_manager import get_logger
from models.database import FleetSyncJob as FleetSyncJobModel
from models.database import FleetSyncNodeState

logger = get_logger(__name__)

# Serialise check-and-insert across all fleet sync entry points to prevent
# TOCTOU races (#1730, #1937, #1979).
fleet_sync_lock = asyncio.Lock()

# Stable advisory lock ID for the fleet sync guard.  The value is arbitrary
# but must be unique across the application.  Using a named constant makes
# it easy to audit all callers.
_FLEET_SYNC_ADVISORY_LOCK_ID = 2401  # matches issue #2401


async def _is_abandoned(db: AsyncSession, job: FleetSyncJobModel, tasks: Mapping[str, asyncio.Task]) -> bool:
    """Whether *job* says "running" and nothing works on it any more (#14863).

    Both must hold: no live task in this process, and no node that began or ended within the silence limit. A single
    node may take longer than the limit, so silence alone proves nothing while the task lives.
    """
    task = tasks.get(job.job_id)
    if task is not None and not task.done():
        return False
    stamps = select(func.max(FleetSyncNodeState.started_at), func.max(FleetSyncNodeState.completed_at))
    seen = (await db.execute(stamps.where(FleetSyncNodeState.job_id == job.job_id))).one()
    last_sign = max((stamp for stamp in seen if stamp is not None), default=job.created_at)
    return shows_no_sign_of_life(last_sign, JOB_SILENCE_LIMIT_SECONDS)


async def _still_blocks(db: AsyncSession, job: FleetSyncJobModel, tasks: Mapping[str, asyncio.Task]) -> bool:
    """Whether *job* stands in the way of a new one; an abandoned one is marked failed, with the caller's commit."""
    if not await _is_abandoned(db, job, tasks):
        return True
    job.status = "failed"
    job.completed_at = datetime.now(timezone.utc)
    job.failure_reason = f"no progress for over {JOB_SILENCE_LIMIT_SECONDS}s and no task left working on it"
    logger.warning("Fleet sync job %s was abandoned; marked failed so that a new one can start", job.job_id)
    return False


async def assert_no_running_sync(db: AsyncSession, tasks: Mapping[str, asyncio.Task]) -> None:
    """Raise 409 if a fleet sync is already running (#1730). *tasks* are this process's live jobs, by job id.

    Shared guard for sync_fleet, run_schedule, and execute_schedule.
    Must be called while holding ``fleet_sync_lock`` to prevent TOCTOU races.

    Two complementary locks prevent the TOCTOU race described in #2401:

    1. ``pg_advisory_xact_lock`` — transaction-scoped advisory lock acquired
       before the SELECT.  Serialises concurrent callers even when the
       FleetSyncJob table is empty (i.e. when FOR UPDATE would lock zero rows
       and therefore provide no protection).

    2. ``.with_for_update()`` — row-level lock kept as defence-in-depth for
       the case where a running job row already exists.  Prevents a second
       transaction from reading a stale "no running job" snapshot after the
       advisory lock is released.
    """
    # Acquire a transaction-scoped advisory lock before reading.  This
    # serialises all concurrent callers regardless of whether any rows exist
    # in the table, closing the zero-row TOCTOU window identified in #2401.
    await db.execute(text("SELECT pg_advisory_xact_lock(:lock_id)").bindparams(lock_id=_FLEET_SYNC_ADVISORY_LOCK_ID))

    # A pending job counts once its task lives: it is about to start. One with the strategy "manual" stays pending.
    started = [job_id for job_id, task in tasks.items() if not task.done()]
    about_to_run = and_(FleetSyncJobModel.status == "pending", FleetSyncJobModel.job_id.in_(started))
    running_result = await db.execute(
        select(FleetSyncJobModel)
        .where(or_(FleetSyncJobModel.status == "running", about_to_run))
        .with_for_update()  # Defence-in-depth: row-level lock when rows exist (#1937)
    )
    if [job for job in running_result.scalars().all() if await _still_blocks(db, job, tasks)]:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Fleet sync already in progress",
        )
