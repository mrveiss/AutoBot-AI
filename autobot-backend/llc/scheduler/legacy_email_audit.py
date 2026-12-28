# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Celery-beat audit: propose a human-approved rewrite of legacy user emails (#18395, #17038).

Reads users and files at most one pending approval naming ids. It never writes a user row; the
rewrite runs only after an admin approves (``user_management.legacy_email_rewrite_action``).
The backend owns this audit because its approval service lives here; the SLM keeps its own
``users`` table in its own database, which this task does not reach.
"""

from celery import shared_task

from autobot_shared.logging_manager import get_logger
from autobot_shared.worker_loop import run_in_worker_loop
from user_management.database import get_async_session_factory
from user_management.legacy_email_audit import propose_legacy_email_rewrite
from utils.celery_reliability import (
    CELERY_MAX_RETRIES,
    CELERY_RETRY_BACKOFF_MAX,
    CELERY_TRANSIENT_ERRORS,
    DeadLetterTask,
)

logger = get_logger(__name__)


@shared_task(
    name="llc.scheduler.legacy_email_audit.run_legacy_email_audit",
    bind=True,
    base=DeadLetterTask,
    autoretry_for=CELERY_TRANSIENT_ERRORS,
    retry_backoff=True,
    retry_jitter=True,
    retry_backoff_max=CELERY_RETRY_BACKOFF_MAX,
    max_retries=CELERY_MAX_RETRIES,
)
def run_legacy_email_audit(self: object) -> dict:  # type: ignore[type-arg]
    """Celery entry point. Returns the counts so a run is legible from the result."""
    return run_in_worker_loop(_async_audit())


async def _async_audit() -> dict:
    """Propose once; the gate service commits and announces the approval it creates."""
    async with get_async_session_factory()() as session:
        return await propose_legacy_email_rewrite(session)


__all__ = ["run_legacy_email_audit"]
