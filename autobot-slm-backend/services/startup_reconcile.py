# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Startup reconciliation of sync jobs a crash or restart interrupted (extracted from main.py, #16375, #22946)."""

import asyncio

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


async def startup_reconcile() -> None:
    """Lifespan step (#16375 extraction): reconcile jobs a crash or restart interrupted."""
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
