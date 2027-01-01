# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Startup reconciliation of jobs a crash or restart interrupted (extracted from main.py, #16375, #22946)."""

import asyncio
from datetime import datetime, timezone

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


async def startup_reconcile() -> None:
    """Lifespan step (#16375 extraction): reconcile jobs a crash or restart interrupted."""
    await _fail_interrupted_backups()  # before the import below, whose failure ends this function
    await _mark_interrupted_restores()

    # One import of api.code_sync: a failed first import is never re-run by a second ``from api.code_sync import``
    # (#22946), and every step below needs it anyway.
    try:
        from api.code_sync import reconcile_stale_fleet_sync_jobs, resume_update_all_orchestration
    except Exception:
        logger.exception("Failed to import the code-sync reconcilers; skipping startup reconciliation")
        return

    # Reconcile stale fleet sync jobs from prior crash (#1729)
    try:
        reconciled = await reconcile_stale_fleet_sync_jobs()
        if reconciled:
            logger.warning("Reconciled %d stale fleet sync job(s)", reconciled)
    except Exception:
        logger.exception("Failed to reconcile stale fleet sync jobs")

    await _reconcile_component_sync_jobs()

    # Resume any update-all fleet stage interrupted by SLM self-update restart (#9971)
    try:
        await resume_update_all_orchestration()
    except Exception:
        logger.exception("Failed to resume update-all orchestration")


async def _fail_interrupted_backups() -> None:
    """Mark the backups whose job ended with an earlier process as failed, with the reason; never fatal (#24368).

    Runs before the first request is served, so a backup of this process cannot be among them; one that has a job
    is left alone all the same. Nothing is deleted: a failed backup is removed by the user, like any other.
    """
    try:
        from sqlalchemy import select

        from models.database import Backup, BackupStatus
        from services.backup_jobs import may_still_start
        from services.database import db_service

        reasons = {
            BackupStatus.IN_PROGRESS.value: "The server was restarted while this backup was being made",
            BackupStatus.PENDING.value: "The server was restarted before this backup started",
        }
        async with db_service.session() as db:
            rows = (await db.execute(select(Backup).where(Backup.status.in_(list(reasons))))).scalars().all()
            orphaned = [row for row in rows if not may_still_start(row.backup_id)]
            for row in orphaned:
                row.error = reasons[row.status]
                row.status = BackupStatus.FAILED.value
                row.completed_at = datetime.now(timezone.utc)
            await db.commit()
        if orphaned:
            logger.warning("Marked %d backup(s) as failed that a restart interrupted", len(orphaned))
    except Exception:
        logger.exception("Failed to mark the backups a restart interrupted")


async def _mark_interrupted_restores() -> None:
    """Mark the restores a restart interrupted as interrupted; never fatal (#24387)."""
    try:
        from services.database import db_service
        from services.restore_record import mark_restores_interrupted

        async with db_service.session() as db:
            marked = await mark_restores_interrupted(db)
        if marked:
            logger.warning("Marked %d restore(s) as interrupted by a restart", marked)
    except Exception:
        logger.exception("Failed to mark the restores a restart interrupted")


async def _reconcile_component_sync_jobs() -> None:
    """Reconcile and re-run component sync jobs a restart interrupted; never fatal."""
    # Reconcile stale component sync jobs from prior crash (#11303).
    # #11437: jobs interrupted by a racing restart are re-queued (once) and
    # re-run here so their post-steps (incl. DB migrations) are not skipped.
    try:
        from api.code_sync import (
            _run_component_resolve_job,
            finish_restarted_resolve_jobs,
            reconcile_stale_component_sync_jobs,
        )

        # #24021: a resolve that ended with our own restart is checked and finished, not run again.
        await finish_restarted_resolve_jobs()
        reconciled_comp, requeued_jobs = await reconcile_stale_component_sync_jobs()
        if reconciled_comp:
            logger.warning("Reconciled %d stale component sync job(s)", reconciled_comp)
        import api.code_sync as _code_sync_mod

        for _job_id, _component in requeued_jobs:
            logger.warning("Re-running interrupted component sync job %s (%s)", _job_id, _component)
            _task = asyncio.create_task(_run_component_resolve_job(_job_id, _component))
            # #11460 review: keep a strong reference (GC) + same #1928 task
            # tracking the endpoint path uses; the runner's finally pops it.
            _code_sync_mod._running_tasks[_job_id] = _task
    except Exception:
        logger.exception("Failed to reconcile stale component sync jobs")
