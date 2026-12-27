# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Runs the audit-chain verification, publishes the chain's head, and raises the alarm (#22005).

``integrity`` reads and judges; this module acts on the judgement. The admin route, the scheduled
verification and the frequent head publication all come through here, so each failed verification is
stored, counted and recorded as one ``audit.integrity_failed`` event whoever started it. It is a
report, never a lockout: nothing here refuses an operation.

Only a verification creates the high-water mark or moves it past a break. The frequent publication
moves an existing mark forward while the row it names is still in place; when it finds a break it
starts a verification instead, so the shortened chain is never published as the new truth unreported.
A break stays in the mark, and in every later report, while the mark goes on covering new rows.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any

from autobot_shared import audit_chain
from autobot_shared.audit_chain import Finding
from autobot_shared.env_utils import env_float_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.monitoring.metrics.audit import set_audit_chain_state
from services.audit import audit, chain_head, integrity
from services.audit.chain_head import HeadMark, Published
from services.audit.integrity import IntegrityReport
from services.audit.taxonomy import AuditAction

logger = get_logger(__name__)

ACTOR = "system:audit_chain"
#: Longest a metrics scrape waits for the published state.
SCRAPE_TIMEOUT_SECONDS = env_float_clamped("AUTOBOT_AUDIT_CHAIN_SCRAPE_TIMEOUT_SECONDS", 2.0, min_v=0.1)


class StartBeyondHead(ValueError):
    """The requested start lies after the end of the chain: a mistaken request, not a missing row."""


def _broken(published: Published, finding: Finding | None, now: str) -> dict[str, Any] | None:
    """The break the next mark carries: the one already there, else the one *finding* reports."""
    if published.mark is not None and published.mark.broken:
        return published.mark.broken
    if finding is None or finding.kind == audit_chain.MARK_INVALID:
        return None
    return {"kind": finding.kind, "seq": finding.seq, "detail": finding.detail, "at": now}


async def _settle_mark(report: IntegrityReport) -> None:
    """Publish the head this run saw: moved forward, past a break it keeps on record, or made again when lost."""
    published, mark, finding = report.published, report.published.mark, report.tail_finding
    if report.tail_check in (integrity.TAIL_UNAVAILABLE, integrity.TAIL_NOT_STARTED):
        return
    if mark is not None and finding is None:
        await _advance(published, report.head_seq, report.head_hash)
        return
    now = datetime.now(timezone.utc).isoformat()
    rebuilt_at = mark.rebuilt_at if mark is not None else now
    new = HeadMark(report.head_seq, report.head_hash or "", rebuilt_at, _broken(published, finding, now))
    if not await chain_head.replace_mark(published, new) or mark is not None:
        return
    report.mark_rebuilt_at = now
    if report.tail_check != integrity.TAIL_BROKEN:
        report.tail_check = integrity.TAIL_REBUILT
    logger.warning("Audit chain: the published head was %s; made again from the table", published.status)


async def _advance(published: Published, seq: int, digest: str | None) -> None:
    mark = published.mark
    if mark is not None and seq > mark.seq:
        await chain_head.replace_mark(published, replace(mark, seq=seq, hash=digest or ""))


async def _publish_live(published: Published, seq: int, digest: str | None) -> None:
    await chain_head.record_live_head(published, seq)
    logger.info("Audit chain head: seq=%d hash=%s", seq, digest)


async def _record_failed(report: IntegrityReport) -> None:
    kinds = dict(report.finding_counts)
    await chain_head.record_failure(integrity.report_summary(report), kinds)
    logger.error("Audit chain verification FAILED: head=%d findings=%s", report.head_seq, kinds)
    await audit.record(
        audit.AuditEvent(
            category=audit.AuditCategory.SECURITY,
            action=AuditAction.AUDIT_INTEGRITY_FAILED.value,
            actor_id=ACTOR,
            resource_type="audit_log",
            outcome="failure",
            metadata={
                "findings": kinds,
                "first_seq": min(finding.seq for finding in report.findings),
                "head_seq": report.head_seq,
                "from_seq": report.from_seq,
            },
        )
    )


async def _record_ok(report: IntegrityReport, published: Published, *, full: bool) -> None:
    """Store a clean run. Only one whose tail matched counts as a success; an unread tail is not stored at all."""
    if report.tail_check == integrity.TAIL_UNAVAILABLE:
        logger.warning("Audit chain: rows verified, but the tail could not be compared; result not stored")
        return
    compared = report.tail_check in (integrity.TAIL_MATCHED, integrity.TAIL_NOT_STARTED)
    scopes = [chain_head.SCOPE_NEW_ROWS, *([chain_head.SCOPE_FULL] if full else [])] if compared else []
    checkpoint = HeadMark(report.head_seq, report.head_hash or "") if report.head_seq else None
    summary, when = integrity.report_summary(report), report.checked_at.timestamp()
    if not await chain_head.record_success(published, summary, checkpoint, when, scopes):
        logger.warning("Audit chain: clean result not stored; a failure was recorded meanwhile, or Redis failed")


async def _run(from_seq: int | None, published: Published, *, covers_chain: bool) -> IntegrityReport:
    """Verify, publish, record. A clean run over part of the chain is returned but not stored as the result."""
    report = await integrity.verify_chain(from_seq, published)
    await _settle_mark(report)
    await _publish_live(published, report.head_seq, report.head_hash)
    if not report.ok:
        await _record_failed(report)
    elif covers_chain:
        await _record_ok(report, published, full=from_seq is None)
    return report


async def verify_now(from_seq: int | None = None) -> IntegrityReport:
    """Verify on demand: the whole chain, or from *from_seq*. ``StartBeyondHead`` when there is nothing there."""
    start = None if from_seq is None or from_seq <= 1 else from_seq
    if start is not None and start > (head := await integrity.live_head_seq()) + 1:
        raise StartBeyondHead(f"The audit chain ends at {head}")
    return await _run(start, await chain_head.read_published(), covers_chain=start is None)


async def _resume_from(published: Published) -> int | None:
    """The row after the checkpoint, or None (verify everything) when the checkpoint cannot be relied on."""
    checkpoint = published.checkpoint
    if published.mark is None or checkpoint is None:
        return None
    if not audit_chain.same_digest(await integrity.hash_at(checkpoint.seq), checkpoint.hash):
        return None  # the full run reports it: the checkpoint is compared like the mark
    return checkpoint.seq + 1


async def verify_scheduled(full: bool = False) -> IntegrityReport:
    """Verify the rows written since the last clean run, or the whole chain when *full* or nothing can be resumed."""
    published = await chain_head.read_published()
    from_seq = None if full else await _resume_from(published)
    return await _run(from_seq, published, covers_chain=True)


async def publish_head() -> int:
    """Publish the table's current head and return its sequence; a break in the tail starts a verification."""
    published = await chain_head.read_published()
    seq, digest, finding = await integrity.head_against(published)
    if finding is not None:
        logger.error("Audit chain: %s at %d while publishing the head; verifying now", finding.kind, finding.seq)
        return (await verify_scheduled()).head_seq
    await _publish_live(published, seq, digest)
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
        set_audit_chain_state(None, {}, {})
    else:
        set_audit_chain_state(state.head_seq, state.last_ok, state.failures)
