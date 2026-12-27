# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Celery beat tasks: verify the audit hash chain and publish its head (#22005).

Three beat entries use these two tasks: the verification of new rows, the daily full verification
(an edit to a row behind the checkpoint is only seen by a full one), and the head publication.
The work is in ``services/audit/chain_watch.py``.
"""

from typing import Any

from autobot_shared.worker_loop import run_in_worker_loop
from celery_app import celery_app
from services.audit import chain_watch


async def _async_verify(full: bool) -> dict[str, Any]:
    report = await chain_watch.verify_scheduled(full=full)
    return {
        "ok": report.ok,
        "from_seq": report.from_seq,
        "head_seq": report.head_seq,
        "rows_checked": report.rows_checked,
        "tail_check": report.tail_check,
        "findings": len(report.findings),
    }


async def _async_publish() -> dict[str, int]:
    return {"head_seq": await chain_watch.publish_head()}


@celery_app.task(name="tasks.verify_audit_chain")
def verify_audit_chain(full: bool = False) -> dict[str, Any]:
    """Verify the audit chain from the last checkpoint, or from the genesis when *full*."""
    return run_in_worker_loop(_async_verify(full))


@celery_app.task(name="tasks.publish_audit_chain_head")
def publish_audit_chain_head() -> dict[str, int]:
    """Publish the audit chain's head outside the table."""
    return run_in_worker_loop(_async_publish())
