# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Celery-beat sweep: dispose due + approved pending_disposal projects (#11129 P2).

Runs nightly at 01:00 UTC. Selects LLCProject rows where lifecycle_state ==
'pending_disposal' and disposal_scheduled_at <= now(UTC), then disposes each
that passes the approval gate (no approval required, or its Approval.status ==
APPROVED).

Beat schedule entry:
    "llc-project-disposal-sweep": {
        "task": "llc.scheduler.project_disposal_sweep.run_disposal_sweep",
        "schedule": crontab(hour=1, minute=0),
    }

The schedule is registered in celery_app.py so that beat picks it up.
"""

from datetime import datetime, timezone

from celery import shared_task
from sqlalchemy import or_, select

from autobot_shared.logging_manager import get_logger
from autobot_shared.worker_loop import run_in_worker_loop
from llc.models.enums import ApprovalStatus
from llc.models.sprint import LLCProject
from llc.services.approval import ApprovalService
from llc.services.code_source_removal import drain_source_removals, propose_stuck
from llc.services.project_disposal import commit_and_drain, dispose
from models.approval import Approval
from user_management.database import get_async_session_factory
from utils.celery_reliability import (
    CELERY_MAX_RETRIES,
    CELERY_RETRY_BACKOFF_MAX,
    CELERY_TRANSIENT_ERRORS,
    DeadLetterTask,
)

logger = get_logger(__name__)


# #11586: transient errors (ConnectionError/TimeoutError/OSError) retry with
# jittered exponential backoff; validation errors fail fast; terminal failures
# are parked in the Redis dead-letter list by DeadLetterTask.
@shared_task(
    name="llc.scheduler.project_disposal_sweep.run_disposal_sweep",
    bind=True,
    base=DeadLetterTask,
    autoretry_for=CELERY_TRANSIENT_ERRORS,
    retry_backoff=True,
    retry_jitter=True,
    retry_backoff_max=CELERY_RETRY_BACKOFF_MAX,
    max_retries=CELERY_MAX_RETRIES,
)
def run_disposal_sweep(self: object) -> dict:  # type: ignore[type-arg]
    """Sync Celery entry point — disposes projects whose retention has elapsed."""
    disposed = run_in_worker_loop(_async_sweep())
    return {"disposed": disposed}


async def _async_sweep() -> int:
    """Inner async body — select due pending_disposal projects and dispose them."""
    factory = get_async_session_factory()
    disposed = 0
    removals: list = []
    async with factory() as session:
        # A NULL disposal_scheduled_at means "no retention window" (approval-only
        # path): treat it as immediately due. A bare ``<= now`` would exclude NULL
        # rows via SQL three-valued logic, stranding approval-only projects forever.
        result = await session.execute(
            select(LLCProject).where(
                LLCProject.lifecycle_state == "pending_disposal",
                or_(
                    LLCProject.disposal_scheduled_at.is_(None),
                    LLCProject.disposal_scheduled_at <= datetime.now(timezone.utc),
                ),
            )
        )
        for project in result.scalars().all():
            if not await _is_disposal_allowed(project, session):
                continue
            removals.append(await dispose(project, session))
            disposed += 1
        await commit_and_drain(session, removals)  # #20160: unlink only after the commit
        await _retry_source_removals(session)
    logger.info("Disposal sweep disposed %d project(s)", disposed)
    return disposed


async def _retry_source_removals(session: object) -> None:
    """Retry owed code-source removals (#22642); entries stuck past the attempt limit are proposed to a person."""
    counts = await drain_source_removals(session)
    approvals = await propose_stuck(session)
    await session.commit()
    logger.info("#22642: code source removal sweep %s", counts)
    for approval in approvals:
        await ApprovalService().publish_requested(approval)


async def _is_disposal_allowed(project: LLCProject, session: object) -> bool:
    """Approval-gated projects dispose only once their Approval is APPROVED (#17043)."""
    if project.disposal_approval_id is None:
        return True
    result = await session.execute(select(Approval).where(Approval.id == project.disposal_approval_id))
    approval = result.scalar_one_or_none()
    return approval is not None and approval.status == ApprovalStatus.APPROVED.value


__all__ = ["run_disposal_sweep"]
