# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The published head, the checkpoint, the stored result and the failure event (#22005).

The table is a small in-memory chain sealed with the real ``audit_chain`` functions; Redis is fakeredis,
so the compare-and-set script really runs. The same cases against PostgreSQL are in ``tests/migrations``.
"""

import json
import time
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import fakeredis
import pytest
import pytest_asyncio

from autobot_shared import audit_chain as chain
from autobot_shared.monitoring.metrics import audit as audit_metrics
from services.audit import audit, chain_head, chain_watch, integrity
from services.audit.integrity import IntegrityReport

KEY = b"k" * 32
GENESIS = chain.genesis_hash(0, None)
_START = datetime(2026, 12, 27, tzinfo=timezone.utc)


def _row(seq: int, prev_hash: str, action: str = "auth.login") -> SimpleNamespace:
    row = SimpleNamespace(
        id=uuid.UUID(int=seq), chain_seq=seq, created_at=_START + timedelta(seconds=seq), action=action
    )
    row.prev_hash = prev_hash
    row.row_hash, row.row_mac = chain.seal_row(row, prev_hash, KEY)
    return row


class Table:
    """``audit_logs`` as a list, with the reads ``integrity`` does; ``verify_chain`` counts what it re-reads."""

    def __init__(self) -> None:
        self.rows: list[SimpleNamespace] = []
        self.verified_from: list[int | None] = []

    def append(self, count: int, action: str = "auth.login") -> None:
        for _ in range(count):
            self.rows.append(_row(len(self.rows) + 1, self.rows[-1].row_hash if self.rows else GENESIS, action))

    @property
    def head(self) -> tuple[int, str | None]:
        return (len(self.rows), self.rows[-1].row_hash) if self.rows else (0, None)

    async def hash_at(self, seq: int) -> str | None:
        return self.rows[seq - 1].row_hash if 0 < seq <= len(self.rows) else None

    async def head_against(self, published):
        session = SimpleNamespace()
        return (*self.head, await integrity._published_finding(session, published, self.head[0]))

    async def verify_chain(self, from_seq: int | None = None) -> IntegrityReport:
        self.verified_from.append(from_seq)
        published = await chain_head.read_mark()
        start = (from_seq or 1) - 1
        rows = self.rows[start:]
        report = IntegrityReport(ok=True, checked_at=datetime.now(timezone.utc), from_seq=start + 1)
        report.head_seq, report.head_hash = self.head
        report.chain_started, report.rows_checked = bool(self.rows), len(rows)
        before = await self.hash_at(start) if start else GENESIS
        report.findings.extend(chain.verify_rows(rows, KEY, genesis=before or "", start_seq=start))
        await integrity._check_tail(SimpleNamespace(), report, published)
        report.ok = not report.findings
        return report


@pytest_asyncio.fixture
async def redis(monkeypatch):
    client = fakeredis.FakeAsyncRedis()
    monkeypatch.setattr(chain_head, "get_async_redis_client", AsyncMock(return_value=client))
    monkeypatch.setattr(chain_head, "chain_key", lambda: (KEY, "kid"))
    yield client
    await client.aclose()


@pytest.fixture
def table(monkeypatch, redis) -> Table:
    fake = Table()
    monkeypatch.setattr(integrity, "verify_chain", fake.verify_chain)
    monkeypatch.setattr(integrity, "hash_at", fake.hash_at)
    monkeypatch.setattr(integrity, "head_against", fake.head_against)
    monkeypatch.setattr(integrity, "_hash_of", lambda _session, seq: fake.hash_at(seq))
    monkeypatch.setattr(integrity, "_last_report", None)
    fake.append(5)
    return fake


@pytest.fixture
def events(monkeypatch) -> AsyncMock:
    recorded = AsyncMock(return_value=True)
    monkeypatch.setattr(audit, "record", recorded)
    return recorded


def _kinds(report: IntegrityReport) -> set[tuple[str, int]]:
    return {(f.kind, f.seq) for f in report.findings}


async def _mark_seq() -> int:
    return (await chain_head.read_mark()).mark.seq


@pytest.mark.asyncio
async def test_a_second_run_reads_only_the_rows_since_the_checkpoint(table, events) -> None:
    assert (await chain_watch.verify_scheduled()).rows_checked == 5
    table.append(2)
    report = await chain_watch.verify_scheduled()
    assert (report.ok, report.from_seq, report.rows_checked) == (True, 6, 2)
    assert table.verified_from == [None, 6]


@pytest.mark.asyncio
async def test_a_full_run_ignores_the_checkpoint(table, events) -> None:
    await chain_watch.verify_scheduled()
    assert (await chain_watch.verify_scheduled(full=True)).rows_checked == 5


@pytest.mark.asyncio
async def test_a_removed_last_row_is_reported_once_its_head_was_published(table, events) -> None:
    await chain_watch.verify_scheduled()
    table.rows.pop()
    report = await chain_watch.verify_scheduled()
    assert _kinds(report) == {(chain.TAIL_TRUNCATED, 5)} and report.tail_check == integrity.TAIL_BROKEN


@pytest.mark.asyncio
async def test_rows_removed_and_replaced_by_new_ones_are_reported(table, events) -> None:
    """The regrown chain verifies on its own and is longer than the published head; only the hash gives it away."""
    await chain_watch.verify_scheduled()
    table.rows.pop()
    table.append(3, action="auth.logout")
    report = await chain_watch.verify_scheduled()
    assert _kinds(report) == {(chain.HEAD_REPLACED, 5)}


@pytest.mark.asyncio
@pytest.mark.parametrize("regrow", [0, 3], ids=["shorter", "regrown"])
async def test_publishing_never_hides_a_cut_tail(table, events, regrow) -> None:
    await chain_watch.verify_scheduled()
    table.rows.pop()
    table.append(regrow, action="auth.logout")
    await chain_watch.publish_head()
    assert await _mark_seq() == 5
    assert not (await chain_watch.verify_scheduled()).ok
    assert await _mark_seq() == 5 and not (await chain_watch.verify_scheduled()).ok


@pytest.mark.asyncio
async def test_publishing_moves_the_mark_forward(table, events) -> None:
    await chain_watch.verify_scheduled()
    table.append(4)
    assert await chain_watch.publish_head() == 9 and await _mark_seq() == 9


@pytest.mark.asyncio
async def test_a_lost_mark_is_rebuilt_by_a_verification_and_says_so(table, events, redis) -> None:
    await chain_watch.verify_scheduled()
    await redis.delete(chain_head.MARK_KEY)
    await chain_watch.publish_head()
    assert (await chain_head.read_mark()).status == chain_head.MISSING, "publishing must not make a new mark"
    report = await chain_watch.verify_scheduled()
    assert report.tail_check == integrity.TAIL_REBUILT and report.rows_checked == 5, "a full run, not a resumed one"
    assert (await chain_watch.last_result())["tail_check"] == integrity.TAIL_REBUILT
    table.append(1)
    later = await chain_watch.verify_scheduled()
    assert later.tail_check == integrity.TAIL_MATCHED and later.mark_rebuilt_at == report.mark_rebuilt_at


@pytest.mark.asyncio
async def test_a_mark_that_was_not_sealed_with_the_key_is_a_finding(table, events, redis) -> None:
    await chain_watch.verify_scheduled()
    envelope = json.loads(await redis.get(chain_head.MARK_KEY))
    body = json.dumps({**json.loads(envelope["body"]), "seq": 1}, sort_keys=True)
    await redis.set(chain_head.MARK_KEY, json.dumps({**envelope, "body": body}))
    report = await chain_watch.verify_scheduled()
    assert _kinds(report) == {(chain.MARK_INVALID, 5)} and report.tail_check == integrity.TAIL_REBUILT


@pytest.mark.asyncio
async def test_a_checkpoint_cannot_be_passed_off_as_the_mark(table, events, redis) -> None:
    await chain_watch.verify_scheduled()
    await redis.set(chain_head.MARK_KEY, await redis.get(chain_head.CHECKPOINT_KEY))
    assert (await chain_head.read_mark()).status == chain_head.INVALID


@pytest.mark.asyncio
async def test_a_failure_writes_one_event_and_the_next_run_is_full(table, events) -> None:
    await chain_watch.verify_scheduled()
    table.rows[2].action = "auth.logout"
    assert (await chain_watch.verify_scheduled()).ok, "an edit behind the checkpoint is what the full run is for"
    assert not (await chain_watch.verify_scheduled(full=True)).ok
    events.assert_awaited_once()
    event = events.await_args.args[0]
    assert (event.action, event.outcome) == ("audit.integrity_failed", "failure")
    assert event.metadata["findings"] == {chain.MODIFIED: 1} and event.metadata["first_seq"] == 3
    assert not (await chain_watch.verify_scheduled()).ok, "the failure must not be covered by a run over new rows"
    assert (await chain_watch.last_result())["ok"] is False


@pytest.mark.asyncio
async def test_a_clean_run_that_a_failure_overtook_is_not_stored(table, events) -> None:
    await chain_watch.verify_scheduled()
    started_from = await chain_head.read_checkpoint()
    clean = await table.verify_chain(6)
    table.rows[2].action = "auth.logout"
    await chain_watch.verify_scheduled(full=True)
    await chain_watch._record_ok(clean, started_from)
    assert (await chain_watch.last_result())["ok"] is False
    assert (await chain_head.read_checkpoint()).mark is None


@pytest.mark.asyncio
async def test_a_clean_run_over_part_of_the_chain_is_not_stored_as_the_result(table, events) -> None:
    assert (await chain_watch.verify_now(4)).ok
    assert await chain_watch.last_result() is None and (await chain_head.read_checkpoint()).mark is None


@pytest.mark.asyncio
async def test_without_redis_the_run_still_reports_and_says_the_tail_was_not_checked(
    table, events, monkeypatch
) -> None:
    monkeypatch.setattr(chain_head, "get_async_redis_client", AsyncMock(return_value=None))
    report = await chain_watch.verify_scheduled()
    assert report.ok and report.tail_check == integrity.TAIL_UNAVAILABLE and report.rows_checked == 5


@pytest.mark.asyncio
async def test_before_the_chain_starts_nothing_is_published(table, events) -> None:
    table.rows.clear()
    report = await chain_watch.verify_scheduled()
    assert report.ok and report.tail_check == integrity.TAIL_NOT_STARTED
    assert (await chain_head.read_mark()).status == chain_head.MISSING


@pytest.fixture
def exported():
    """The audit series a scrape would show now, by sample name and kind."""
    from prometheus_client import CollectorRegistry

    registry = CollectorRegistry()
    audit_metrics.AuditMetricsRecorder(registry)

    def _read(name: str, **labels: str) -> float | None:
        return registry.get_sample_value(name, labels)

    yield _read
    audit_metrics.set_audit_chain_state(None, None, {})


@pytest.mark.asyncio
async def test_the_metrics_show_the_head_the_last_success_and_each_failure_kind(table, events, exported) -> None:
    before = time.time()
    await chain_watch.verify_scheduled()
    await chain_watch.publish_head()
    await chain_watch.refresh_metrics()
    failures = "autobot_audit_chain_verification_failures_total"
    assert exported("autobot_audit_chain_head_seq") == 5
    assert exported("autobot_audit_chain_last_success_timestamp_seconds") >= before - 1
    assert {exported(failures, kind=kind) for kind in chain.FINDING_KINDS} == {0}
    table.rows.pop()
    await chain_watch.verify_scheduled()
    await chain_watch.publish_head()
    await chain_watch.refresh_metrics()
    assert exported("autobot_audit_chain_head_seq") == 4, "the gauge follows the table down; the mark does not"
    assert exported(failures, kind=chain.TAIL_TRUNCATED) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("client", [AsyncMock(return_value=None), AsyncMock(side_effect=RuntimeError("boom"))])
async def test_an_unknown_state_exports_no_series_rather_than_zero(table, exported, monkeypatch, client) -> None:
    audit_metrics.set_audit_chain_state(5, 1.0, {chain.MODIFIED: 0})
    monkeypatch.setattr(chain_head, "get_async_redis_client", client)
    await chain_watch.refresh_metrics()
    assert exported("autobot_audit_chain_head_seq") is None
    assert exported("autobot_audit_chain_verification_failures_total", kind=chain.MODIFIED) is None
