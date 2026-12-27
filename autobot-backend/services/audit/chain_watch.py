# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Runs the audit-chain verification, publishes the chain's head, and raises the alarm (#22005).

``integrity`` reads and judges; this module acts on the judgement. The admin route, the scheduled
verification and the frequent head publication all come through here, so each failed verification is
stored, counted and recorded as one ``audit.integrity_failed`` event whoever started it. It is a
report, never a lockout: nothing here refuses an operation.

Only a verification may create the high-water mark. The frequent publication moves an existing mark
forward while the row it names is still in place; when the mark is missing or the tail does not match,
it leaves everything as it is. Otherwise it would publish the shortened chain as the new truth before
a verification had looked.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import datetime, timezone
from typing import Any

from autobot_shared import audit_chain
from autobot_shared.env_utils import env_float_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.monitoring.metrics.audit import set_audit_chain_state
from services.audit import audit, chain_head, integrity
from services.audit.chain_head import HeadMark, SealedRead
from services.audit.integrity import IntegrityReport
from services.audit.taxonomy import AuditAction

logger = get_logger(__name__)

ACTOR = "system:audit_chain"
#: Longest a metrics scrape waits for the published state.
SCRAPE_TIMEOUT_SECONDS = env_float_clamped("AUTOBOT_AUDIT_CHAIN_SCRAPE_TIMEOUT_SECONDS", 2.0, min_v=0.1)


async def _settle_mark(report: IntegrityReport) -> None:
    """Move the mark to the head this run saw, or make a lost one again and say so in *report*."""
    if not audit_chain.is_digest(report.head_hash):
        return
    if report.tail_check == integrity.TAIL_MATCHED:
        await _advance(report.published, report.head_seq, report.head_hash)
    elif report.tail_check in (integrity.TAIL_MISSING, integrity.TAIL_INVALID):
        rebuilt_at = datetime.now(timezone.utc).isoformat()
        if await chain_head.replace_mark(report.published, HeadMark(report.head_seq, report.head_hash, rebuilt_at)):
            report.tail_check, report.mark_rebuilt_at = integrity.TAIL_REBUILT, rebuilt_at
            logger.warning(
                "Audit chain: the published head was %s and was rebuilt from the table at seq=%d; "
                "rows removed from the end before now cannot be detected",
                report.published.status,
                report.head_seq,
            )


async def _advance(published: SealedRead, seq: int, digest: str) -> None:
    mark = published.mark
    if mark is not None and seq > mark.seq:
        await chain_head.replace_mark(published, HeadMark(seq, digest, mark.rebuilt_at))


async def _record_failed(report: IntegrityReport) -> None:
    kinds = Counter(finding.kind for finding in report.findings)
    await chain_head.record_failure(integrity.report_summary(report), set(kinds))
    logger.error("Audit chain verification FAILED: head=%d findings=%s", report.head_seq, dict(kinds))
    await audit.record(
        audit.AuditEvent(
            category=audit.AuditCategory.SECURITY,
            action=AuditAction.AUDIT_INTEGRITY_FAILED.value,
            actor_id=ACTOR,
            resource_type="audit_log",
            outcome="failure",
            metadata={
                "findings": dict(kinds),
                "first_seq": min(finding.seq for finding in report.findings),
                "head_seq": report.head_seq,
                "from_seq": report.from_seq,
            },
        )
    )


async def _record_ok(report: IntegrityReport, checkpoint: SealedRead) -> None:
    """Store a clean run, unless a run that failed meanwhile dropped the checkpoint this one started from."""
    if audit_chain.is_digest(report.head_hash):
        if not await chain_head.replace_checkpoint(checkpoint, HeadMark(report.head_seq, report.head_hash)):
            logger.info("Audit chain: clean result not stored; the checkpoint moved meanwhile or Redis is unavailable")
            return
    await chain_head.record_success(integrity.report_summary(report), report.checked_at.timestamp())


async def _run(from_seq: int | None, checkpoint: SealedRead, *, covers_chain: bool) -> IntegrityReport:
    """Verify, publish, record. A clean run over part of the chain is returned but not stored as the result."""
    report = await integrity.verify_chain(from_seq)
    await _settle_mark(report)
    if not report.ok:
        await _record_failed(report)
    elif covers_chain:
        await _record_ok(report, checkpoint)
    return report


async def verify_now(from_seq: int | None = None) -> IntegrityReport:
    """Verify on demand: the whole chain, or from *from_seq*."""
    checkpoint = await chain_head.read_checkpoint()
    return await _run(from_seq, checkpoint, covers_chain=from_seq is None or from_seq <= 1)


async def _resume_from(checkpoint: SealedRead) -> int | None:
    """The row after the checkpoint, or None (verify everything) when the checkpoint cannot be relied on."""
    if checkpoint.mark is None or (await chain_head.read_mark()).mark is None:
        return None
    if not audit_chain.same_digest(await integrity.hash_at(checkpoint.mark.seq), checkpoint.mark.hash):
        logger.warning("Audit chain: the row at the checkpoint changed; verifying from the genesis")
        return None
    return checkpoint.mark.seq + 1


async def verify_scheduled(full: bool = False) -> IntegrityReport:
    """Verify the rows written since the last clean run, or the whole chain when *full* or nothing can be resumed."""
    checkpoint = await chain_head.read_checkpoint()
    from_seq = None if full else await _resume_from(checkpoint)
    return await _run(from_seq, checkpoint, covers_chain=True)


async def publish_head() -> int:
    """Publish the table's current head; returns its sequence. Never creates or lowers the mark."""
    published = await chain_head.read_mark()
    seq, digest, finding = await integrity.head_against(published)
    await chain_head.record_live_head(seq)
    logger.info("Audit chain head: seq=%d hash=%s", seq, digest)
    if finding is not None:
        logger.error("Audit chain: the published head was left in place: %s at %d", finding.kind, finding.seq)
    elif published.mark is None:
        logger.info("Audit chain: no head to move forward (%s); the next verification decides", published.status)
    elif audit_chain.is_digest(digest):
        await _advance(published, seq, digest)
    return seq


async def last_result() -> dict[str, Any] | None:
    """The last recorded result of any process, else this process's own last run."""
    stored = await chain_head.stored_result()
    if stored is not None:
        return stored
    last = integrity.last_report()
    return integrity.report_summary(last) if last else None


async def refresh_metrics() -> None:
    """Hand the published state to the metrics before a scrape; without it the chain series are left out.

    The verification runs in a Celery worker, which nothing scrapes, so the values travel through Redis.
    """
    try:
        state = await asyncio.wait_for(chain_head.read_state(), timeout=SCRAPE_TIMEOUT_SECONDS)
    except Exception as exc:  # noqa: BLE001 -- a scrape must still return every other metric
        logger.warning("audit chain: metrics state unavailable: %s", type(exc).__name__)
        state = None
    if state is None:
        set_audit_chain_state(None, None, {})
    else:
        set_audit_chain_state(state.head_seq, state.last_ok, state.failures)
