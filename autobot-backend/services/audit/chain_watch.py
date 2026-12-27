# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Runs the audit-chain verification, publishes the chain's head, and raises the alarm (#22005).

``integrity`` reads and judges; this module acts on the judgement. The admin route, the scheduled
verification and the frequent head publication all come through here, so each failed verification is
stored, counted and recorded as one ``audit.integrity_failed`` event whoever started it. It is a
report, never a lockout: nothing here refuses an operation.

A lost high-water mark is made again by a verification, or by a publication that reports a fault at the
tail. Otherwise the frequent publication moves an existing mark forward while the row it names is still in
place. When it finds a break it moves the mark past it with the break on record, and only the publication
whose move succeeded reports it: one break, one failure, and never a verification of the whole chain inside
a job that runs every minute. A break stays in the mark, and in every later report, while the mark goes on
covering new rows. Its failure event names it too, so a mark that is lost gets it back from the audit log.
Until that event is written the mark says that one is due, and every publication tries again.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import replace
from typing import Any

from autobot_shared import audit_chain
from autobot_shared.env_utils import env_float_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.monitoring.metrics.audit import set_audit_chain_state
from services.audit import audit, chain_head, db_guard, integrity
from services.audit.chain_head import HeadMark, Published
from services.audit.db_guard import ACTOR
from services.audit.integrity import IntegrityReport
from services.audit.taxonomy import AuditAction

logger = get_logger(__name__)

#: Longest a metrics scrape waits for the published state.
SCRAPE_TIMEOUT_SECONDS = env_float_clamped("AUTOBOT_AUDIT_CHAIN_SCRAPE_TIMEOUT_SECONDS", 2.0, min_v=0.1)
#: Findings a failure event names by kind and sequence; the stored result lists more.
_EVENT_FINDINGS = 20
#: This process's own last run that may stand for the state of the chain, for when Redis has no result.
_last_report: IntegrityReport | None = None


class StartBeyondHead(ValueError):
    """The requested start lies after the end of the chain: a mistaken request, not a missing row."""


def _new_breaks(report: IntegrityReport) -> list[dict[str, Any]]:
    """The breaks *report* found at the tail, as they are kept on record. A mark that cannot be read is none."""
    at = report.checked_at.isoformat()
    return [
        {"kind": finding.kind, "seq": finding.seq, "detail": finding.detail, "at": at}
        for finding in report.tail_findings
        if finding.kind != audit_chain.MARK_INVALID
    ]


def _breaks(report: IntegrityReport) -> tuple[dict[str, Any], ...]:
    """The breaks to keep on record after *report*: those already there, and those it found."""
    return chain_head.kept_breaks((*report.published.breaks, *_new_breaks(report)))


async def _settle_mark(report: IntegrityReport) -> bool:
    """Publish the head this run saw, and say whether that made a new mark or moved one past a break."""
    published, mark = report.published, report.published.mark
    if report.tail_check in (integrity.TAIL_UNAVAILABLE, integrity.TAIL_NOT_STARTED):
        return False
    if mark is not None and not report.tail_findings:
        await _advance(published, report.head_seq, report.head_hash)
        return False
    rebuilt_at = mark.rebuilt_at if mark is not None else report.checked_at.isoformat()
    due = bool(_new_breaks(report)) or (mark is not None and mark.event_due)
    moved = HeadMark(report.head_seq, report.head_hash or "", rebuilt_at, _breaks(report), due)
    if not await chain_head.replace_mark(published, moved):
        return False
    if mark is None:
        report.mark_rebuilt_at = rebuilt_at
        if report.tail_check != integrity.TAIL_BROKEN:
            report.tail_check = integrity.TAIL_REBUILT
        logger.warning("Audit chain: the published head was %s; made again from the table", published.status)
    return True


async def _advance(published: Published, seq: int, digest: str | None) -> None:
    mark = published.mark
    if mark is not None and seq > mark.seq:
        await chain_head.replace_mark(published, replace(mark, seq=seq, hash=digest or ""))


async def _publish_live(published: Published, seq: int, digest: str | None) -> None:
    await chain_head.record_live_head(published, seq)
    logger.info("Audit chain head: seq=%d hash=%s", seq, digest)


async def _store_verified(report: IntegrityReport, **counted: Iterable[str]) -> bool:
    """Store *report* and the checkpoint it reached."""
    checkpoint = HeadMark(report.head_seq, report.head_hash or "") if report.head_seq else None
    summary, when = integrity.report_summary(report), report.checked_at.timestamp()
    return await chain_head.record_verified(report.published, summary, checkpoint, when, **counted)


async def _write_event(report: IntegrityReport) -> None:
    """Write the event of a failed run; when the audit log refuses it, the mark goes on saying that one is due."""
    if await audit.record(_failure_event(report)):
        await chain_head.event_recorded(_breaks(report))
    else:
        logger.error("Audit chain: the event of this failure was not written; the next publication tries again")


def _failure_event(report: IntegrityReport) -> audit.AuditEvent:
    """The event of a failed run. ``breaks`` and ``nothing_new`` are read back by ``integrity``."""
    mark = report.published.mark
    # An event that was still due when its break was accepted is written all the same: it is the break's record.
    named = report.findings or [finding for finding, _who in report.accepted_findings]
    return audit.AuditEvent(
        category=audit.AuditCategory.SECURITY,
        action=AuditAction.AUDIT_INTEGRITY_FAILED.value,
        actor_id=ACTOR,
        resource_type="audit_log",
        outcome="failure",
        metadata={
            "findings": dict(report.finding_counts),
            "found_at": [[finding.kind, finding.seq] for finding in report.findings[:_EVENT_FINDINGS]],
            "first_seq": min((finding.seq for finding in named), default=report.head_seq),
            "head_seq": report.head_seq,
            "from_seq": report.from_seq,
            "nothing_new": report.nothing_new and not (mark and mark.event_due),
            "breaks": list(_breaks(report)),
        },
    )


async def _record_failed(report: IntegrityReport, *, covers_chain: bool) -> None:
    """Store, count and record a failure. A run that only repeats a break on record keeps its checkpoint."""
    kinds, stored = dict(report.finding_counts), True
    if not report.nothing_new:
        stored = await chain_head.record_chain_failure(integrity.report_summary(report), kinds)
    elif covers_chain and report.tail_check != integrity.TAIL_UNAVAILABLE:
        stored = await _store_verified(report, kinds=kinds)
    logger.error("Audit chain verification FAILED: head=%d findings=%s", report.head_seq, kinds)
    if not stored:
        logger.error("Audit chain: that result was not stored; Redis failed, or another failure came first")
    await _write_event(report)


async def _record_ok(report: IntegrityReport, *, full: bool) -> bool:
    """Store a clean run, and say whether it is stored as a success.

    Only a run whose tail matched counts as one; an unread tail is not stored at all.
    """
    if report.tail_check == integrity.TAIL_UNAVAILABLE:
        logger.warning("Audit chain: rows verified, but the tail could not be compared; result not stored")
        return False
    compared = report.tail_check in (integrity.TAIL_MATCHED, integrity.TAIL_NOT_STARTED)
    scopes = [chain_head.SCOPE_NEW_ROWS, *([chain_head.SCOPE_FULL] if full else [])] if compared else []
    if not await _store_verified(report, scopes=scopes):
        logger.warning("Audit chain: clean result not stored; a failure was recorded meanwhile, or Redis failed")
        return False
    return compared


async def _run(from_seq: int | None, published: Published, *, covers_chain: bool) -> IntegrityReport:
    """Verify, publish, record. A clean run over part of the chain is returned but is never the last result."""
    global _last_report
    report = await integrity.verify_chain(from_seq, published)
    await _settle_mark(report)
    await _publish_live(published, report.head_seq, report.head_hash)
    if covers_chain or not report.ok:
        _last_report = report
    full, succeeded = covers_chain and from_seq is None, False
    if not report.ok:
        await _record_failed(report, covers_chain=covers_chain)
    elif covers_chain:
        succeeded = await _record_ok(report, full=full)
    if not full:
        return report
    if not succeeded:
        await db_guard.check()
    elif await db_guard.ensure_on(report):  # a success puts the database guard into effect (#22004)
        # A row could still change until that moment, so what the database keeps from now on is verified as well.
        # Only once: the guard is recorded, so this second run does not switch it on.
        return await _run(None, await integrity.published_with_breaks(), covers_chain=True)
    return report


async def verify_now(from_seq: int | None = None) -> IntegrityReport:
    """Verify on demand: the whole chain, or from *from_seq*. ``StartBeyondHead`` when there is nothing there."""
    start = None if from_seq is None or from_seq <= 1 else from_seq
    if start is not None and start > (head := await integrity.live_head_seq()) + 1:
        raise StartBeyondHead(f"The audit chain ends at {head}")
    return await _run(start, await integrity.published_with_breaks(), covers_chain=start is None)


async def _resume_from(published: Published) -> int | None:
    """The row after the checkpoint, or None (verify everything) when the checkpoint cannot be relied on."""
    checkpoint = published.checkpoint
    if published.mark is None or checkpoint is None:
        return None
    if not audit_chain.same_digest(await integrity.hash_at(checkpoint.seq), checkpoint.hash):
        return None  # the full run reports it: the checkpoint is compared like the mark
    if await integrity.new_failure_after(checkpoint.seq):
        return None  # Redis did not take that failure, or the checkpoint would be gone
    return checkpoint.seq + 1


async def verify_scheduled(full: bool = False) -> IntegrityReport:
    """Verify the rows written since the last clean run, or the whole chain when *full* or nothing can be resumed."""
    published = await integrity.published_with_breaks()
    from_seq = None if full else await _resume_from(published)
    return await _run(from_seq, published, covers_chain=True)


async def publish_head() -> int:
    """Publish the table's current head and return its sequence; a break in the tail is reported once."""
    report = await integrity.tail_report(await integrity.published_with_breaks())
    published = report.published
    await _publish_live(published, report.head_seq, report.head_hash)
    if not report.tail_findings:
        await _advance(published, report.head_seq, report.head_hash)
        if published.mark is not None and published.mark.event_due:
            await _write_event(report)
        return report.head_seq
    found = ", ".join(f"{finding.kind} at {finding.seq}" for finding in report.tail_findings)
    logger.error("Audit chain: %s while publishing the head", found)
    if await _settle_mark(report):  # the mark is past the break now, so the next publication does not find it again
        await _record_failed(report, covers_chain=False)
    return report.head_seq


async def last_result() -> dict[str, Any] | None:
    """The last recorded result of any process, else this process's own last run."""
    stored = await chain_head.stored_result()
    if stored is not None:
        return stored
    return integrity.report_summary(_last_report) if _last_report else None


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
