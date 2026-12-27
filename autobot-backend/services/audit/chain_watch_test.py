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

    async def live_head_seq(self) -> int:
        return len(self.rows)

    async def head_against(self, published):
        return (*self.head, await integrity._published_finding(None, published, self.head[0]))

    async def verify_chain(self, from_seq=None, published=None) -> IntegrityReport:
        self.verified_from.append(from_seq)
        start = (from_seq or 1) - 1
        rows = self.rows[start:]
        report = IntegrityReport(ok=True, checked_at=datetime.now(timezone.utc), from_seq=start + 1)
        report.head_seq, report.head_hash = self.head
        report.chain_started, report.rows_checked = bool(self.rows), len(rows)
        before = await self.hash_at(start) if start else GENESIS
        report.add(chain.verify_rows(rows, KEY, genesis=before or "", start_seq=start))
        await integrity._check_tail(None, report, published)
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
    monkeypatch.setattr(integrity, "live_head_seq", fake.live_head_seq)
    monkeypatch.setattr(integrity, "_hash_of", lambda _session, seq: fake.hash_at(seq))
    monkeypatch.setattr(integrity, "_last_report", None)
    fake.append(5)
    return fake


@pytest.fixture
def events(monkeypatch, table) -> AsyncMock:
    """Recorded failure events; each adds a row to the chain, as the real one does."""

    async def _record(event) -> bool:
        table.append(1, action=event.action)
        return True

    recorded = AsyncMock(side_effect=_record)
    monkeypatch.setattr(audit, "record", recorded)
    return recorded


def _kinds(report: IntegrityReport) -> set[tuple[str, int]]:
    return {(f.kind, f.seq) for f in report.findings}


async def _mark() -> chain_head.HeadMark:
    return (await chain_head.read_published()).mark


def _cut(table: Table, count: int = 1, regrow: int = 0) -> None:
    del table.rows[-count:]
    table.append(regrow, action="auth.logout")


@pytest.mark.asyncio
async def test_a_second_run_reads_only_the_rows_since_the_checkpoint(table, events) -> None:
    assert (await chain_watch.verify_scheduled()).rows_checked == 5
    table.append(2)
    report = await chain_watch.verify_scheduled()
    assert (report.ok, report.from_seq, report.rows_checked) == (True, 6, 2)
    assert table.verified_from == [None, 6]
    assert (await chain_watch.verify_scheduled(full=True)).rows_checked == 7


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("regrow", "found"),
    [(0, (chain.TAIL_TRUNCATED, 5)), (3, (chain.HEAD_REPLACED, 5))],
    ids=["shorter", "regrown"],
)
async def test_a_cut_tail_is_reported_and_stays_on_record(table, events, regrow, found) -> None:
    """A regrown chain verifies on its own and is longer than the published head; only the hash gives it away."""
    await chain_watch.verify_scheduled()
    _cut(table, regrow=regrow)
    report = await chain_watch.verify_scheduled()
    assert _kinds(report) == {found} and report.tail_check == integrity.TAIL_BROKEN
    for _ in range(2):  # the event is a new row, which must neither hide the break nor add a second one
        later = await chain_watch.verify_scheduled()
        assert _kinds(later) == {found} and later.tail_check == integrity.TAIL_BROKEN
    assert events.await_count == 3


@pytest.mark.asyncio
async def test_after_a_break_the_mark_goes_on_covering_new_rows(table, events) -> None:
    await chain_watch.verify_scheduled()
    _cut(table)
    await chain_watch.verify_scheduled()
    table.append(6)
    await chain_watch.publish_head()
    assert (await _mark()).seq == len(table.rows) and (await _mark()).broken["seq"] == 5
    head = len(table.rows)
    _cut(table, 2)
    assert _kinds(await chain_watch.verify_scheduled()) == {(chain.TAIL_TRUNCATED, 5), (chain.TAIL_TRUNCATED, head - 1)}


@pytest.mark.asyncio
@pytest.mark.parametrize("regrow", [0, 3], ids=["shorter", "regrown"])
async def test_publishing_a_cut_tail_starts_a_verification(table, events, regrow) -> None:
    await chain_watch.verify_scheduled()
    _cut(table, regrow=regrow)
    await chain_watch.publish_head()
    events.assert_awaited_once()
    assert (await chain_watch.last_result())["tail_check"] == integrity.TAIL_BROKEN
    await chain_watch.publish_head()
    events.assert_awaited_once()  # a break on record is not found anew every minute


@pytest.mark.asyncio
async def test_publishing_moves_the_mark_forward(table, events) -> None:
    await chain_watch.verify_scheduled()
    table.append(4)
    assert await chain_watch.publish_head() == 9 and (await _mark()).seq == 9


@pytest.mark.asyncio
async def test_an_overtaken_publisher_writes_neither_an_older_mark_nor_an_older_live_head(table, events) -> None:
    await chain_watch.verify_scheduled()
    slow, slow_seq, slow_hash = await chain_head.read_published(), *table.head
    table.append(1)
    await chain_watch.publish_head()
    await chain_watch._publish_live(slow, slow_seq, slow_hash)
    await chain_watch._advance(slow, slow_seq, slow_hash)
    assert (await chain_head.read_state()).head_seq == 6 and (await _mark()).seq == 6


@pytest.mark.asyncio
async def test_a_lost_mark_is_made_again_by_a_verification_and_says_so(table, events, redis) -> None:
    await chain_watch.verify_scheduled()
    await redis.delete(chain_head.MARK_KEY)
    await chain_watch.publish_head()
    assert await _mark() is None, "publishing must not make a new mark"
    report = await chain_watch.verify_scheduled()
    assert report.tail_check == integrity.TAIL_REBUILT and report.rows_checked == 5, "a full run, not a resumed one"
    assert (await chain_watch.last_result())["tail_check"] == integrity.TAIL_REBUILT
    table.append(1)
    later = await chain_watch.verify_scheduled()
    assert later.tail_check == integrity.TAIL_MATCHED and later.mark_rebuilt_at == report.mark_rebuilt_at


@pytest.mark.asyncio
async def test_a_rebuilt_mark_is_not_counted_as_a_success(table, events) -> None:
    assert (await chain_watch.verify_scheduled()).tail_check == integrity.TAIL_REBUILT
    assert (await chain_head.read_state()).last_ok == {}
    await chain_watch.verify_scheduled()
    assert set((await chain_head.read_state()).last_ok) == {chain_head.SCOPE_NEW_ROWS}
    await chain_watch.verify_scheduled(full=True)
    assert set((await chain_head.read_state()).last_ok) == {chain_head.SCOPE_NEW_ROWS, chain_head.SCOPE_FULL}


@pytest.mark.asyncio
async def test_a_cut_tail_is_still_found_when_the_mark_is_lost_too(table, events, redis) -> None:
    await chain_watch.verify_scheduled()
    await redis.delete(chain_head.MARK_KEY)
    _cut(table)
    report = await chain_watch.verify_scheduled()
    assert _kinds(report) == {(chain.TAIL_TRUNCATED, 5)} and report.tail_check == integrity.TAIL_BROKEN
    assert _kinds(await chain_watch.verify_scheduled()) == {(chain.TAIL_TRUNCATED, 5)}


async def _resealed_by_someone_else(redis) -> None:
    envelope = json.loads(await redis.get(chain_head.MARK_KEY))
    body = json.dumps({**json.loads(envelope["body"]), "seq": 1}, sort_keys=True)
    await redis.set(chain_head.MARK_KEY, json.dumps({**envelope, "body": body}))


async def _checkpoint_in_its_place(redis) -> None:
    await redis.set(chain_head.MARK_KEY, await redis.get(chain_head.CHECKPOINT_KEY))


async def _not_text(redis) -> None:
    await redis.set(chain_head.MARK_KEY, b"\xff\xfe")


async def _not_a_string_key(redis) -> None:
    await redis.delete(chain_head.MARK_KEY)
    await redis.lpush(chain_head.MARK_KEY, "x")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "spoil",
    [_resealed_by_someone_else, _checkpoint_in_its_place, _not_text, _not_a_string_key],
    ids=lambda f: f.__name__,
)
async def test_a_mark_not_sealed_with_the_key_is_a_finding_and_is_replaced(table, events, redis, spoil) -> None:
    await chain_watch.verify_scheduled()
    await spoil(redis)
    report = await chain_watch.verify_scheduled()
    assert _kinds(report) == {(chain.MARK_INVALID, 5)} and report.tail_check == integrity.TAIL_REBUILT
    assert (await _mark()).seq == 5 and (await chain_watch.verify_scheduled()).ok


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
@pytest.mark.parametrize("earlier_runs", [0, 1], ids=["no checkpoint yet", "checkpoint there"])
async def test_a_clean_run_that_a_failure_overtook_is_not_stored(table, events, earlier_runs) -> None:
    for _ in range(earlier_runs):
        await chain_watch.verify_scheduled()
    seen = await chain_head.read_published()
    clean = await table.verify_chain(None, seen)
    table.rows[2].action = "auth.logout"
    await chain_watch.verify_scheduled(full=True)
    await chain_watch._record_ok(clean, seen, full=True)
    assert (await chain_watch.last_result())["ok"] is False
    assert (await chain_head.read_published()).checkpoint is None and (await chain_head.read_state()).last_ok == {}


@pytest.mark.asyncio
async def test_a_clean_run_over_part_of_the_chain_is_not_stored_as_the_result(table, events) -> None:
    assert (await chain_watch.verify_now(4)).ok
    assert await chain_watch.last_result() is None and (await chain_head.read_published()).checkpoint is None


@pytest.mark.asyncio
async def test_a_start_past_the_end_is_refused_and_raises_no_alarm(table, events) -> None:
    with pytest.raises(chain_watch.StartBeyondHead):
        await chain_watch.verify_now(7)
    events.assert_not_awaited()
    assert table.verified_from == [] and await chain_watch.last_result() is None
    assert (await chain_watch.verify_now(6)).ok


@pytest.mark.asyncio
async def test_without_redis_the_run_reports_the_tail_as_unknown_and_stores_nothing(table, events, monkeypatch) -> None:
    working = chain_head.get_async_redis_client
    monkeypatch.setattr(chain_head, "get_async_redis_client", AsyncMock(return_value=None))
    unread = await chain_head.read_published()
    report = await chain_watch.verify_scheduled()
    assert report.ok and report.tail_check == integrity.TAIL_UNAVAILABLE and report.rows_checked == 5
    events.assert_not_awaited()
    monkeypatch.setattr(chain_head, "get_async_redis_client", working)
    await chain_watch._record_ok(report, unread, full=True)  # Redis back in time for the write
    assert await chain_watch.last_result() is None and (await chain_head.read_state()).last_ok == {}


@pytest.mark.asyncio
async def test_before_the_chain_starts_nothing_is_published(table, events) -> None:
    table.rows.clear()
    report = await chain_watch.verify_scheduled()
    assert report.ok and report.tail_check == integrity.TAIL_NOT_STARTED and await _mark() is None


def test_a_report_lists_a_limited_number_of_findings_and_counts_them_all(monkeypatch) -> None:
    monkeypatch.setattr(integrity, "MAX_LISTED_FINDINGS", 3)
    report = IntegrityReport(ok=True, checked_at=_START)
    report.add(chain.Finding(chain.MAC_INVALID, seq) for seq in range(1, 11))
    assert not report.ok and len(report.findings) == 3
    assert integrity.report_summary(report)["finding_counts"] == {chain.MAC_INVALID: 10}


@pytest.fixture
def exported():
    """The audit series a scrape would show now, by sample name and labels."""
    from prometheus_client import CollectorRegistry

    registry = CollectorRegistry()
    audit_metrics.AuditMetricsRecorder(registry)

    def _read(name: str, **labels: str) -> float | None:
        return registry.get_sample_value(name, labels)

    yield _read
    audit_metrics.set_audit_chain_state(None, {}, {})


_LAST_OK = "autobot_audit_chain_last_success_timestamp_seconds"
_FAILURES = "autobot_audit_chain_verification_failures_total"


@pytest.mark.asyncio
async def test_the_metrics_show_the_head_the_last_success_and_each_failure_kind(table, events, exported) -> None:
    before = time.time()
    await chain_watch.verify_scheduled()
    await chain_watch.verify_scheduled(full=True)
    await chain_watch.refresh_metrics()
    assert exported("autobot_audit_chain_head_seq") == 5
    assert all(exported(_LAST_OK, scope=scope) >= before - 1 for scope in ("new_rows", "full"))
    assert {exported(_FAILURES, kind=kind) for kind in chain.FINDING_KINDS} == {0}
    _cut(table, 2)
    await chain_watch.publish_head()
    await chain_watch.refresh_metrics()
    assert exported("autobot_audit_chain_head_seq") == 3, "the gauge follows the table down"
    assert exported(_FAILURES, kind=chain.TAIL_TRUNCATED) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("client", [AsyncMock(return_value=None), AsyncMock(side_effect=RuntimeError("boom"))])
async def test_an_unknown_state_exports_no_series_rather_than_zero(table, exported, monkeypatch, client) -> None:
    audit_metrics.set_audit_chain_state(5, {"new_rows": 1.0}, {chain.MODIFIED: 0})
    monkeypatch.setattr(chain_head, "get_async_redis_client", client)
    await chain_watch.refresh_metrics()
    assert exported("autobot_audit_chain_head_seq") is None and exported(_LAST_OK, scope="new_rows") is None
    assert exported(_FAILURES, kind=chain.MODIFIED) is None
