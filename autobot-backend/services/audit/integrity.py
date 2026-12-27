# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Verification of the ``audit_logs`` hash chain (#17219).

``verify_chain`` streams the chained rows in ``chain_seq`` order and reports, with the sequence
where each was found: a modified row, a removed row (a gap), a reordered row, a row whose MAC does
not verify, and a row inserted without a chain entry (the count of ``chain_seq IS NULL`` rows
differs from the genesis anchor's ``pre_chain_count``). It uses the same hash and serialization as
the writer (``autobot_shared/audit_chain.py``).

A removed tail row leaves a chain that still verifies, so the table is also compared with the head
published in Redis (``chain_head``, #22005); ``tail_check`` says how that comparison went. Limits,
stated: rows removed before their head was published, or before a lost head was made again, are not
detectable, and the database does not yet refuse a change (#22004). A failed verification is a
report, never a lockout: nothing here blocks an operation.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable

from sqlalchemy import func, select

from autobot_shared import audit_chain
from autobot_shared.audit_chain import Finding
from autobot_shared.audit_chain_writer import chain_key
from autobot_shared.env_utils import env_int, env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.user_management.models.audit import AuditLog
from autobot_shared.user_management.models.audit_chain_anchor import GENESIS_KIND, AuditChainAnchor
from services.audit import chain_head
from services.audit.chain_head import HeadMark, Published
from services.audit.taxonomy import AuditAction
from user_management.database import db_session_context

logger = get_logger(__name__)

#: Rows read per batch while verifying.
VERIFY_BATCH_SIZE = env_int("AUTOBOT_AUDIT_VERIFY_BATCH_SIZE", 1000)
#: Findings in rows a report lists; past it they are only counted, so a chain broken at every row stays a small
#: report. What the tail comparison found is always listed, and first.
MAX_LISTED_FINDINGS = env_int_clamped("AUTOBOT_AUDIT_VERIFY_MAX_FINDINGS", 200, min_v=1)

#: Failure events looked through for the breaks on record: a day of hourly runs without Redis, and some room.
_EVENTS_READ = 50

# ``IntegrityReport.tail_check``: how the table compared with the published head.
TAIL_NOT_STARTED = "not_started"  # nothing chained and nothing published
TAIL_MATCHED = "matched"
TAIL_BROKEN = "broken"  # published rows are gone or replaced, now or earlier
TAIL_MISSING = "missing"  # no published head: rows removed from the end cannot be excluded
TAIL_INVALID = "invalid"  # the published head was not sealed with the chain key
TAIL_REBUILT = "rebuilt"  # it was missing or invalid, and this run published a new one from the table
TAIL_UNAVAILABLE = "unavailable"  # Redis could not be read
_UNREADABLE_TAIL = {
    chain_head.MISSING: TAIL_MISSING,
    chain_head.INVALID: TAIL_INVALID,
    chain_head.UNAVAILABLE: TAIL_UNAVAILABLE,
}


@dataclass
class IntegrityReport:
    """The result of one verification run."""

    ok: bool
    checked_at: datetime
    rows_checked: int = 0
    chain_started: bool = False
    head_seq: int = 0
    head_hash: str | None = None
    pre_chain_count: int = 0
    unchained_count: int = 0
    from_seq: int = 1
    findings: list[Finding] = field(default_factory=list)
    tail_check: str = TAIL_UNAVAILABLE
    #: When a lost mark was last made again from the table; the tail before then was never compared.
    mark_rebuilt_at: str | None = None
    #: Every finding by kind; ``findings`` lists at most ``MAX_LISTED_FINDINGS`` of them.
    finding_counts: Counter[str] = field(default_factory=Counter)
    #: What comparing the tail found in this run, as opposed to a break already on record.
    tail_finding: Finding | None = None
    #: How many of the findings repeat a break already on record.
    on_record: int = 0
    #: The published state read before this run, which its writes are checked against.
    published: Published = field(default_factory=lambda: Published(chain_head.UNAVAILABLE), repr=False)

    def add(self, found: Iterable[Finding]) -> None:
        """Count every finding and list the first ones; any finding makes the report a failed one."""
        for finding in found:
            self.ok = False
            self.finding_counts[finding.kind] += 1
            if len(self.findings) < MAX_LISTED_FINDINGS:
                self.findings.append(finding)

    def add_tail(self, fresh: Finding | None, on_record: list[Finding]) -> None:
        """Count and list what the tail comparison found, ahead of the findings in rows whatever their number."""
        self.tail_finding, self.on_record = fresh, len(on_record)
        found = [*([fresh] if fresh else []), *on_record]
        self.ok = self.ok and not found
        self.finding_counts.update(finding.kind for finding in found)
        self.findings[:0] = found

    @property
    def nothing_new(self) -> bool:
        """Whether this failed report only repeats breaks already on record."""
        return not self.ok and self.tail_finding is None and self.finding_counts.total() == self.on_record


_last_report: IntegrityReport | None = None


def last_report() -> IntegrityReport | None:
    """The result of the most recent run in this process, or None."""
    return _last_report


async def _genesis(session: Any) -> Any:
    stmt = select(AuditChainAnchor).where(AuditChainAnchor.kind == GENESIS_KIND)
    return (await session.execute(stmt)).scalars().first()


async def current_head(session: Any) -> tuple[int, str | None]:
    """``(chain_seq, row_hash)`` of the last chained row, ``(0, None)`` when there is none."""
    stmt = select(AuditLog.chain_seq, AuditLog.row_hash).where(AuditLog.chain_seq.is_not(None))
    row = (await session.execute(stmt.order_by(AuditLog.chain_seq.desc()).limit(1))).first()
    return (int(row.chain_seq), row.row_hash) if row else (0, None)


async def _hash_of(session: Any, seq: int) -> str | None:
    stmt = select(AuditLog.row_hash).where(AuditLog.chain_seq == seq)
    return (await session.execute(stmt)).scalars().first()


async def hash_at(seq: int) -> str | None:
    """The stored hash of the row at *seq*, None when there is no such row."""
    async with db_session_context() as session:
        return await _hash_of(session, seq)


async def _broken_since(session: Any, mark: HeadMark, head_seq: int) -> Finding | None:
    """A finding when the row *mark* names is gone or is another row; sequence 0 names none."""
    if head_seq < mark.seq:
        detail = f"{mark.seq - head_seq} row(s) removed from the end; the published head is {mark.seq}"
        return Finding(audit_chain.TAIL_TRUNCATED, head_seq + 1, detail)
    if mark.seq and not audit_chain.same_digest(await _hash_of(session, mark.seq), mark.hash):
        return Finding(audit_chain.HEAD_REPLACED, mark.seq, "the row at the published head is not the one published")
    return None


async def _published_finding(session: Any, published: Published, head_seq: int) -> Finding | None:
    """What the published head and the checkpoint say about the tail; None when it matches or neither is there."""
    for mark in (published.mark, published.checkpoint):
        finding = await _broken_since(session, mark, head_seq) if mark else None
        if finding:
            return finding
    if published.status == chain_head.INVALID:
        return Finding(audit_chain.MARK_INVALID, head_seq, "the published head does not verify under the key")
    return None


async def tail_report(published: Published) -> IntegrityReport:
    """A report on the tail alone: the current head and how the table compares with *published*; no row is verified."""
    async with db_session_context() as session:
        await _snapshot(session)
        head_seq, head_hash = await current_head(session)
        report = IntegrityReport(ok=True, checked_at=datetime.now(timezone.utc), from_seq=head_seq + 1)
        report.head_seq, report.head_hash = head_seq, head_hash
        await _check_tail(session, report, published)
        genesis = await _genesis(session) if report.tail_finding else None
        if genesis is not None:  # this report will be stored, so it carries the row counts like any other
            report.chain_started, report.pre_chain_count = True, int(genesis.pre_chain_count)
            report.unchained_count, unchained = await _unchained_finding(session, genesis, head_seq)
            report.add([unchained] if unchained else [])
        return report


def _failure_events() -> Any:
    return select(AuditLog.details).where(AuditLog.action == AuditAction.AUDIT_INTEGRITY_FAILED.value)


def breaks_named_by(events: Iterable[dict[str, Any] | None]) -> tuple[dict[str, Any], ...]:
    """Every break in the *details* of failure events, oldest event first, each once.

    All of the events count, not the newest alone: a long run that began before a break was recorded, or one
    without Redis, writes a later event that does not name it.
    """
    found: dict[tuple[str, int], dict[str, Any]] = {}
    for details in events:
        for item in (details or {}).get("breaks") or ():
            found.setdefault((item["kind"], item["seq"]), item)
    return chain_head.kept_breaks(found.values())


async def recorded_breaks() -> tuple[dict[str, Any], ...]:
    """The breaks at the tail that the newest failure events name: the copy that outlives the published state."""
    async with db_session_context() as session:
        stmt = _failure_events().order_by(AuditLog.created_at.desc()).limit(_EVENTS_READ)
        events = (await session.execute(stmt)).scalars().all()
    return breaks_named_by(reversed(events))


async def new_failure_after(seq: int) -> bool:
    """Whether a failure event after row *seq* reports more than what was on record.

    The checkpoint should be gone after one. It is still there when Redis did not take the failure.
    """
    async with db_session_context() as session:
        events = (await session.execute(_failure_events().where(AuditLog.chain_seq > seq))).scalars().all()
    return any(not (details or {}).get("nothing_new") for details in events)


async def live_head_seq() -> int:
    """The sequence of the last chained row, 0 when there is none."""
    async with db_session_context() as session:
        return (await current_head(session))[0]


def _tail_status(report: IntegrityReport, published: Published) -> str:
    fresh, mark = report.tail_finding, published.mark
    if published.status == chain_head.UNAVAILABLE:
        return TAIL_UNAVAILABLE  # breaks known from the audit log are findings, but this tail was not compared
    if (fresh and fresh.kind != audit_chain.MARK_INVALID) or published.breaks:
        return TAIL_BROKEN
    if published.status == chain_head.MISSING and not report.head_seq:
        return TAIL_NOT_STARTED
    return TAIL_MATCHED if mark else _UNREADABLE_TAIL[published.status]


async def _check_tail(session: Any, report: IntegrityReport, published: Published) -> None:
    """Compare the tail with the published state, and repeat every break already on record."""
    report.published = published
    earlier = [Finding(b["kind"], b["seq"], f"{b['detail']} (found {b['at']})") for b in published.breaks]
    report.add_tail(await _published_finding(session, published, report.head_seq), earlier)
    report.mark_rebuilt_at = published.mark.rebuilt_at if published.mark else None
    report.tail_check = _tail_status(report, published)


async def _start_hash(session: Any, genesis: Any, start_seq: int) -> str | None:
    """The hash the row after *start_seq* must link to; None when that row is gone."""
    if start_seq <= audit_chain.GENESIS_SEQ:
        return genesis.hash
    return await _hash_of(session, start_seq)


async def _batches(session: Any, after_seq: int):
    """Chained rows after *after_seq*, ``VERIFY_BATCH_SIZE`` at a time, in sequence order."""
    while True:
        stmt = select(AuditLog).where(AuditLog.chain_seq > after_seq).order_by(AuditLog.chain_seq)
        rows = (await session.execute(stmt.limit(VERIFY_BATCH_SIZE))).scalars().all()
        if not rows:
            return
        yield rows
        after_seq = int(rows[-1].chain_seq)
        session.expunge_all()


async def _unchained_finding(session: Any, genesis: Any, head_seq: int) -> tuple[int, Finding | None]:
    """``(live count, finding)``: the unchained-row count must equal what the genesis recorded."""
    count = int((await session.execute(select(func.count()).where(AuditLog.chain_seq.is_(None)))).scalar_one())
    if count == genesis.pre_chain_count:
        return count, None
    where = await _position_of(session, genesis, head_seq)
    detail = f"{count} row(s) without a chain entry; the genesis recorded {genesis.pre_chain_count}"
    return count, Finding(audit_chain.UNCHAINED, where, detail)


async def _position_of(session: Any, genesis: Any, head_seq: int) -> int:
    """Where, by time, the newest unchained row written since the genesis sits in the chain.

    Approximate: it is the last chained row not newer than that row. The head when nothing placed it
    (a removed pre-chain row leaves no row to place).
    """
    stmt = select(func.max(AuditLog.created_at)).where(
        AuditLog.chain_seq.is_(None), AuditLog.created_at >= genesis.created_at
    )
    latest = (await session.execute(stmt)).scalar()
    if latest is None:
        return head_seq
    stmt = select(func.max(AuditLog.chain_seq)).where(AuditLog.created_at <= latest)
    return int((await session.execute(stmt)).scalar() or head_seq)


def _genesis_findings(genesis: Any, key: bytes) -> list[Finding]:
    """The anchor is itself covered: its hash binds the pre-chain count, its MAC the hash."""
    expected = audit_chain.genesis_hash(int(genesis.pre_chain_count), genesis.pre_chain_max_created_at)
    found = []
    if not audit_chain.same_digest(expected, genesis.hash):
        found.append(
            Finding(audit_chain.MODIFIED, audit_chain.GENESIS_SEQ, "genesis hash does not match its recorded count")
        )
    if not (
        audit_chain.is_digest(genesis.hash)
        and audit_chain.same_digest(audit_chain.row_mac(key, genesis.hash), genesis.mac)
    ):
        found.append(
            Finding(audit_chain.MAC_INVALID, audit_chain.GENESIS_SEQ, "genesis mac does not verify under the key")
        )
    return found


async def _verify(session: Any, genesis: Any, from_seq: int) -> IntegrityReport:
    key, _kid = chain_key()
    start_seq = max(from_seq - 1, audit_chain.GENESIS_SEQ)
    head_seq, head_hash = await current_head(session)
    report = IntegrityReport(ok=True, checked_at=datetime.now(timezone.utc), chain_started=True, from_seq=start_seq + 1)
    report.head_seq, report.head_hash, report.pre_chain_count = head_seq, head_hash, int(genesis.pre_chain_count)
    report.add(_genesis_findings(genesis, key))
    start_hash = await _start_hash(session, genesis, start_seq)
    if start_hash is None:
        report.add([Finding(audit_chain.GAP, start_seq, "the row before the requested start is missing")])
        start_hash = ""
    verifier = audit_chain.ChainVerifier(key, prev_seq=start_seq, prev_hash=start_hash)
    async for rows in _batches(session, start_seq):
        report.add(f for row in rows for f in verifier.check(row))
    report.rows_checked = verifier.rows_checked
    report.unchained_count, unchained = await _unchained_finding(session, genesis, head_seq)
    report.add([unchained] if unchained else [])
    return report


async def _without_genesis(session: Any) -> IntegrityReport:
    """No genesis anchor: fine before the first chained insert, a finding once any row is chained."""
    head_seq, head_hash = await current_head(session)
    report = IntegrityReport(ok=True, checked_at=datetime.now(timezone.utc), head_seq=head_seq, head_hash=head_hash)
    if head_seq:
        detail = "genesis anchor missing although chained rows exist"
        report.add([Finding(audit_chain.GENESIS_MISSING, audit_chain.GENESIS_SEQ, detail)])
    return report


async def _invalid_sequences(session: Any) -> list[Finding]:
    """Stored rows whose ``chain_seq`` is below 1: the scan starts above 0, so they would otherwise go unread.

    Sequence 0 belongs to the genesis anchor, never to an ``audit_logs`` row. Reads stored rows only.
    """
    stmt = select(AuditLog.chain_seq).where(AuditLog.chain_seq < 1).order_by(AuditLog.chain_seq)
    seqs = (await session.execute(stmt)).scalars().all()
    return [Finding(audit_chain.MODIFIED, int(seq), "chain_seq below 1: the row is outside the chain") for seq in seqs]


async def _snapshot(session: Any) -> None:
    """One REPEATABLE READ snapshot for every read of a pass, so head, anchor and rows describe one state."""
    if session.get_bind().dialect.name == "postgresql":
        await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})


async def _run(session: Any, from_seq: int | None, published: Published) -> IntegrityReport:
    await _snapshot(session)
    genesis = await _genesis(session)
    report = await (_without_genesis(session) if genesis is None else _verify(session, genesis, from_seq or 1))
    report.add(await _invalid_sequences(session))
    await _check_tail(session, report, published)
    return report


async def verify_chain(from_seq: int | None = None, published: Published | None = None) -> IntegrityReport:
    """Verify the chain from *from_seq* (default: the genesis) and remember the result.

    The tail is compared with *published*, read now when not given. It must be read before the table's
    snapshot: a row committed in between is then newer than the published head, not missing.

    Raises ``ChainKeyUnavailable`` when the MAC key cannot be derived: without it a MAC cannot be checked.
    """
    global _last_report
    published = published or await chain_head.read_published()
    async with db_session_context() as session:
        report = await _run(session, from_seq, published)
    _last_report = report
    logger.info(
        "Audit chain verified: ok=%s rows=%d findings=%d", report.ok, report.rows_checked, report.finding_counts.total()
    )
    return report


def report_summary(report: IntegrityReport) -> dict[str, Any]:
    """*report* as plain JSON-able data: the one shape the API and the CLI both emit."""
    return {
        "ok": report.ok,
        "checked_at": report.checked_at.isoformat(),
        "rows_checked": report.rows_checked,
        "chain_started": report.chain_started,
        "head_seq": report.head_seq,
        "head_hash": report.head_hash,
        "pre_chain_count": report.pre_chain_count,
        "unchained_count": report.unchained_count,
        "from_seq": report.from_seq,
        "tail_check": report.tail_check,
        "mark_rebuilt_at": report.mark_rebuilt_at,
        "finding_counts": dict(report.finding_counts),
        "findings": [{"kind": f.kind, "seq": f.seq, "detail": f.detail} for f in report.findings],
    }


def main(argv: list[str] | None = None) -> int:
    """CLI: ``python -m services.audit.integrity [--from-seq N]``; exit 0 when the chain verifies, 1 when not."""
    import argparse  # noqa: PLC0415
    import asyncio  # noqa: PLC0415
    import json  # noqa: PLC0415
    import sys  # noqa: PLC0415

    parser = argparse.ArgumentParser(description="Verify the audit_logs hash chain (#17219)")
    parser.add_argument("--from-seq", type=int, default=None, help="verify from this chain_seq (default: the genesis)")
    report = asyncio.run(verify_chain(parser.parse_args(argv).from_seq))
    sys.stdout.write(json.dumps(report_summary(report), indent=2) + "\n")
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
