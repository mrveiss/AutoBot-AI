# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Celery-beat sweep: finish attachment file work the request path could not (#19756).

Two passes, in this order:

1. **Retry owed removals.** Every row in the attachment deletion outbox is a file whose
   attachment row a caller already deleted. The file is unlinked and the entry removed; a
   failure keeps the entry, with its error, for a later tick, and after repeated failures the
   entry is marked stuck, skipped and counted in the result. This decides nothing new about
   what is deleted (#17038) -- it completes a delete somebody asked for.
2. **Settle stale staging files.** A staged file whose row was committed is published to its
   final path; one with no row, older than ``AUTOBOT_LLC_ATTACHMENT_STAGING_MAX_AGE_SECONDS``,
   is moved to ``.staging/quarantine``. Nothing is deleted. Only the staging directory is read.
3. **Propose orphan files.** Files in the final store with no attachment row are counted and
   raised as one approval proposal for a person (#20160, #17038). Nothing is deleted or moved.
"""

from celery import shared_task

from autobot_shared.logging_manager import get_logger
from autobot_shared.worker_loop import run_in_worker_loop
from llc.services import attachment_orphans as orphans
from llc.services.accessors import get_attachment_service
from llc.services.approval import ApprovalService
from llc.services.attachment_service import attachment_storage_root
from user_management.database import get_async_session_factory
from utils.celery_reliability import (
    CELERY_MAX_RETRIES,
    CELERY_RETRY_BACKOFF_MAX,
    CELERY_TRANSIENT_ERRORS,
    DeadLetterTask,
)

logger = get_logger(__name__)


@shared_task(
    name="llc.scheduler.attachment_file_sweep.run_attachment_file_sweep",
    bind=True,
    base=DeadLetterTask,
    autoretry_for=CELERY_TRANSIENT_ERRORS,
    retry_backoff=True,
    retry_jitter=True,
    retry_backoff_max=CELERY_RETRY_BACKOFF_MAX,
    max_retries=CELERY_MAX_RETRIES,
)
def run_attachment_file_sweep(self: object) -> dict:  # type: ignore[type-arg]
    """Celery entry point. Returns the counts so a run is legible from the result."""
    return run_in_worker_loop(_async_sweep())


async def _async_sweep() -> dict:
    service = get_attachment_service()
    factory = get_async_session_factory()
    async with factory() as session:
        outbox = await service.drain_removals(session)
        staging = await service.sweep_staging(session)
        _log_outbox(outbox, staging)
        # The approval request lives here, not in AttachmentService: approval reaches the accessors,
        # which import the attachment service, so the service must not depend on it (#20160, #17586).
        found, approval = await orphans.propose_orphan_files(session, attachment_storage_root())
        await session.commit()
    await _publish(approval)
    logger.info("#20160: attachment file sweep orphans %s", found)
    return {**outbox, **staging, **found}


def _log_outbox(outbox: dict, staging: dict) -> None:
    """Log the outbox and staging passes before the orphan pass, so its failure cannot hide them."""
    # Every number is reported, zeros included: a sweep that found nothing and one that did
    # not run must not look the same in the logs.
    logger.info("#19756: attachment file sweep outbox %s; staging %s", outbox, staging)
    if outbox["held_back"]:
        logger.warning(
            "#20226: %d attachment file removal(s) wait for the attachment volume, which is not mounted here",
            outbox["held_back"],
        )
    if outbox["other_root"]:
        logger.warning(
            "#19756: %d attachment file removal(s) belong to another node's storage and were not drained here",
            outbox["other_root"],
        )
    if outbox["stuck"]:
        logger.error("#19756: %d attachment file removal(s) are stuck and need a person", outbox["stuck"])


async def _publish(approval: object) -> None:
    """Announce a committed proposal; a failure is logged with its id, not swallowed."""
    if approval is None:
        return
    try:
        await ApprovalService().publish_requested(approval)
    except Exception as exc:
        logger.warning("#20160: publishing orphan-file proposal %s failed: %s", approval.id, type(exc).__name__)


__all__ = ["run_attachment_file_sweep"]
