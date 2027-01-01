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
from services.audit import audit, chain_head, chain_watch, db_guard, integrity
from services.audit.integrity import IntegrityReport

KEY = b"k" * 32
GENESIS = chain.genesis_hash(0, None)
_START = datetime(2026, 12, 27, tzinfo=timezone.utc)


def _row(seq: int, prev_hash: str, action: str, details: dict | None) -> SimpleNamespace:
    created_at = _START + timedelta(seconds=seq)
    row = SimpleNamespace(
        id=uuid.UUID(int=seq), chain_seq=seq, created_at=created_at, action=action, details=details or {}
    )
    row.prev_hash = prev_hash
    row.row_hash, row.row_mac = chain.seal_row(row, prev_hash, KEY)
    return row


class Table:
    """``audit_logs`` as a list, with the reads ``integrity`` does; ``verify_chain`` counts what it re-reads."""

    def __init__(self) -> None:
        self.rows: list[SimpleNamespace] = []
        self.verified_from: list[int | None] = []

    def append(self, count: int, action: str = "auth.login", details: dict | None = None) -> None:
        for _ in range(count):
            before = self.rows[-1].row_hash if self.rows else GENESIS
            self.rows.append(_row(len(self.rows) + 1, before, action, details))

    @property
    def head(self) -> tuple[int, str | None]:
        return (len(self.rows), self.rows[-1].row_hash) if self.rows else (0, None)

    async def hash_at(self, seq: int) -> str | None:
        return self.rows[seq - 1].row_hash if 0 < seq <= len(self.rows) else None

    async def live_head_seq(self) -> int:
        return len(self.rows)

    async def tail_report(self, published) -> IntegrityReport:
        report = IntegrityReport(ok=True, checked_at=datetime.now(timezone.utc))
        report.head_seq, report.head_hash = self.head
        await integrity._check_tail(None, report, published)
        return report

    def failures(self, after: int = 0) -> list[dict]:
        return [row.details for row in self.rows[after:] if row.action == "audit.integrity_failed"]

    async def recorded_breaks(self) -> tuple:
        return integrity.breaks_named_by(self.failures())

    async def new_failure_after(self, seq: int) -> bool:
        return any(not details["nothing_new"] for details in self.failures(seq))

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
    for read in ("verify_chain", "tail_report", "hash_at", "live_head_seq", "recorded_breaks", "new_failure_after"):
        monkeypatch.setattr(integrity, read, getattr(fake, read))
    monkeypatch.setattr(integrity, "_hash_of", lambda _session, seq: fake.hash_at(seq))
    monkeypatch.setattr(chain_watch, "_last_report", None)
    monkeypatch.setattr(db_guard, "ensure_on", AsyncMock(return_value=False))
    monkeypatch.setattr(db_guard, "check", AsyncMock())
    fake.append(5)
    return fake


@pytest.fixture
def events(monkeypatch, table) -> AsyncMock:
    """Recorded failure events; each adds a row to the chain, as the real one does."""

    async def _record(event) -> bool:
        table.append(1, action=event.action, details=event.metadata)
        return True

    recorded = AsyncMock(side_effect=_record)
    monkeypatch.setattr(audit, "record", recorded)
    return recorded


async def _refused(_event) -> bool:
    """An audit log that takes no event."""
    return False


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
@pytest.mark.parametrize(
    ("removed", "regrow", "found"),
    [
        (4, 4, {(chain.HEAD_REPLACED, 8), (chain.HEAD_REPLACED, 5)}),
        (4, 2, {(chain.TAIL_TRUNCATED, 7), (chain.HEAD_REPLACED, 5)}),
        (4, 0, {(chain.TAIL_TRUNCATED, 5)}),
        (2, 2, {(chain.HEAD_REPLACED, 8)}),
    ],
    ids=["both replaced", "one cut, one replaced", "one cut that both see", "only the head"],
)
async def test_the_head_and_the_checkpoint_are_both_compared(table, events, removed, regrow, found) -> None:
    await chain_watch.verify_scheduled()  # the checkpoint is at 5
    table.append(3)
    await chain_watch.publish_head()  # and the head at 8
    _cut(table, removed, regrow=regrow)
    report = await chain_watch.verify_scheduled()
    assert _kinds(report) == found and len(report.findings) == len(found)
    assert {(item["kind"], item["seq"]) for item in (await _mark()).breaks} == found
    assert _kinds(await chain_watch.verify_scheduled()) == found, "neither may be lost with the checkpoint"


@pytest.mark.asyncio
async def test_a_break_on_record_does_not_make_every_run_a_full_one(table, events) -> None:
    await chain_watch.verify_scheduled()
    _cut(table)
    await chain_watch.verify_scheduled()
    assert (await chain_watch.verify_scheduled()).from_seq == 1, "the run after a failure reads everything"
    head = len(table.rows)
    later = await chain_watch.verify_scheduled()
    assert later.from_seq == head and later.rows_checked == 1 and later.nothing_new and not later.ok
    assert [call.args[0].metadata["nothing_new"] for call in events.await_args_list] == [False, True, True]
    state = await chain_head.read_state()
    assert state.failures[chain.TAIL_TRUNCATED] == 3, "it is still counted, so the alert stays"
    assert (await chain_watch.last_result())["ok"] is False


@pytest.mark.asyncio
async def test_after_a_break_the_mark_goes_on_covering_new_rows(table, events) -> None:
    await chain_watch.verify_scheduled()
    _cut(table)
    await chain_watch.verify_scheduled()
    table.append(6)
    await chain_watch.publish_head()
    assert (await _mark()).seq == len(table.rows) and [b["seq"] for b in (await _mark()).breaks] == [5]
    both = {(chain.TAIL_TRUNCATED, 5), (chain.TAIL_TRUNCATED, len(table.rows) - 1)}
    _cut(table, 2)
    assert _kinds(await chain_watch.verify_scheduled()) == both
    assert _kinds(await chain_watch.verify_scheduled()) == both, "a second break stays on record like the first"


@pytest.mark.asyncio
async def test_the_mark_keeps_the_first_break_and_the_newest_ones(table, events, monkeypatch) -> None:
    monkeypatch.setattr(chain_head, "MAX_BREAKS", 3)
    await chain_watch.verify_scheduled()
    for _ in range(5):
        table.append(3)
        await chain_watch.publish_head()
        _cut(table)
        await chain_watch.publish_head()
    seqs = [call.args[0].metadata["found_at"][0][1] for call in events.await_args_list]
    assert seqs == [8, 11, 14, 17, 20] and [b["seq"] for b in (await _mark()).breaks] == [8, 17, 20]


@pytest.mark.asyncio
@pytest.mark.parametrize("regrow", [0, 3], ids=["shorter", "regrown"])
async def test_publishing_reports_a_cut_tail_once_and_verifies_nothing_itself(table, events, regrow) -> None:
    await chain_watch.verify_scheduled()
    _cut(table, regrow=regrow)
    assert await chain_watch.publish_head() == 4 + regrow
    events.assert_awaited_once()
    assert table.verified_from == [None], "a full run must not sit in the job that runs every minute"
    result = await chain_watch.last_result()
    assert "this_process_only" not in result, "a shared result is not marked"
    assert result["ok"] is False and result["tail_check"] == integrity.TAIL_BROKEN
    assert (await chain_head.read_published()).checkpoint is None, "the next scheduled run is a full one"
    await chain_watch.publish_head()
    events.assert_awaited_once()  # a break on record is not found anew every minute


@pytest.mark.asyncio
async def test_two_publications_that_see_the_same_break_report_it_once(table, events, monkeypatch) -> None:
    await chain_watch.verify_scheduled()
    _cut(table)
    seen = await chain_head.read_published()
    await chain_watch.publish_head()
    monkeypatch.setattr(integrity, "published_with_breaks", AsyncMock(return_value=seen))
    await chain_watch.publish_head()
    events.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_failure_redis_did_not_take_still_makes_the_next_run_a_full_one(table, events, monkeypatch) -> None:
    await chain_watch.verify_scheduled()
    table.rows[2].action = "auth.logout"
    with monkeypatch.context() as patched:
        patched.setattr(chain_head, "record_chain_failure", AsyncMock(return_value=False))
        assert not (await chain_watch.verify_scheduled(full=True)).ok
    assert (await chain_head.read_published()).checkpoint is not None, "control: the checkpoint survived"
    assert not (await chain_watch.verify_scheduled()).ok
    assert table.verified_from == [None, None, None]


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
    db_guard.ensure_on.assert_not_awaited()  # #22004: neither run may switch the database guard on
    await chain_watch.verify_scheduled(full=True)
    assert set((await chain_head.read_state()).last_ok) == {chain_head.SCOPE_NEW_ROWS, chain_head.SCOPE_FULL}
    db_guard.ensure_on.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_cut_tail_is_still_found_when_the_mark_is_lost_too(table, events, redis) -> None:
    await chain_watch.verify_scheduled()
    await redis.delete(chain_head.MARK_KEY)
    _cut(table)
    report = await chain_watch.verify_scheduled()
    assert _kinds(report) == {(chain.TAIL_TRUNCATED, 5)} and report.tail_check == integrity.TAIL_BROKEN
    assert _kinds(await chain_watch.verify_scheduled()) == {(chain.TAIL_TRUNCATED, 5)}


@pytest.mark.asyncio
@pytest.mark.parametrize("spoiled", [None, b"not a mark"], ids=["deleted", "overwritten"])
async def test_a_break_outlives_the_mark_that_carried_it(table, events, redis, spoiled) -> None:
    """Emptying Redis must not turn a cut chain into a clean one: the failure event names the break too."""
    await chain_watch.verify_scheduled()
    _cut(table)
    await chain_watch.publish_head()
    await redis.flushall()
    if spoiled:
        await redis.set(chain_head.MARK_KEY, spoiled)
    report = await chain_watch.verify_scheduled()
    assert (chain.TAIL_TRUNCATED, 5) in _kinds(report) and report.tail_check == integrity.TAIL_BROKEN
    assert report.mark_rebuilt_at is not None
    assert _kinds(await chain_watch.verify_scheduled()) == {(chain.TAIL_TRUNCATED, 5)}


@pytest.mark.asyncio
@pytest.mark.parametrize("found_by", ["publish_head", "verify_scheduled"])
async def test_an_event_the_audit_log_refused_is_written_by_a_later_publication(table, events, redis, found_by) -> None:
    await chain_watch.verify_scheduled()
    _cut(table)
    write, events.side_effect = events.side_effect, _refused
    await getattr(chain_watch, found_by)()
    await chain_watch.publish_head()
    assert events.await_count == 2 and (await _mark()).event_due and not table.failures(), "control: none was written"

    events.side_effect = write
    await chain_watch.publish_head()
    await chain_watch.publish_head()
    (written,) = table.failures()
    assert [b["seq"] for b in written["breaks"]] == [5] and not written["nothing_new"]
    assert not (await _mark()).event_due
    await redis.flushall()
    assert (chain.TAIL_TRUNCATED, 5) in _kinds(await chain_watch.verify_scheduled())


@pytest.mark.asyncio
async def test_an_event_does_not_stand_for_a_break_it_does_not_name(table, events) -> None:
    await chain_watch.verify_scheduled()
    _cut(table)
    events.side_effect = _refused
    await chain_watch.publish_head()
    await chain_head.event_recorded([{"kind": chain.TAIL_TRUNCATED, "seq": 99}])
    assert (await _mark()).event_due


def test_a_later_event_that_does_not_name_a_break_does_not_hide_it() -> None:
    """A run that began before the break was recorded and failed over something else writes such an event."""
    first, second = ({"kind": chain.TAIL_TRUNCATED, "seq": seq, "detail": "cut", "at": str(seq)} for seq in (5, 9))
    events = [{"breaks": [first]}, {"breaks": [first, second]}, {"breaks": []}, {}, None]
    assert integrity.breaks_named_by(events) == (first, second)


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
async def test_an_unreadable_mark_does_not_hide_what_the_checkpoint_shows(table, events, redis) -> None:
    await chain_watch.verify_scheduled()
    await _not_text(redis)
    _cut(table)
    report = await chain_watch.verify_scheduled()
    assert _kinds(report) == {(chain.TAIL_TRUNCATED, 5), (chain.MARK_INVALID, 4)}
    assert [item["seq"] for item in (await _mark()).breaks] == [5], "an unreadable mark is no break to keep"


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
    await chain_watch._record_ok(clean, full=True)
    assert (await chain_watch.last_result())["ok"] is False
    assert (await chain_head.read_published()).checkpoint is None and (await chain_head.read_state()).last_ok == {}


@pytest.mark.asyncio
async def test_an_older_clean_run_that_ends_later_does_not_replace_the_newer_result(table, events) -> None:
    await chain_watch.verify_scheduled()
    seen = await chain_head.read_published()
    slow_full = await table.verify_chain(None, seen)
    table.append(2)
    newer = await chain_watch.verify_scheduled()
    before = (await chain_head.read_state()).last_ok[chain_head.SCOPE_NEW_ROWS]
    await chain_watch._record_ok(slow_full, full=True)
    assert (await chain_watch.last_result())["head_seq"] == newer.head_seq == 7
    assert (await chain_head.read_published()).checkpoint.seq == 7, "the next run must not start further back"
    times = (await chain_head.read_state()).last_ok
    assert times[chain_head.SCOPE_NEW_ROWS] == before, "nor may the last success go back"
    assert times[chain_head.SCOPE_FULL] == pytest.approx(slow_full.checked_at.timestamp()), "it was a full run"


@pytest.mark.asyncio
async def test_a_time_stored_by_a_clock_that_ran_ahead_is_replaced_by_the_next_run(table, events) -> None:
    await chain_watch.verify_scheduled()
    ahead = await table.verify_chain(None, await chain_head.read_published())
    ahead.checked_at += timedelta(days=1)
    await chain_watch._record_ok(ahead, full=True)
    table.append(2)
    report = await chain_watch.verify_scheduled(full=True)
    assert (await chain_watch.last_result())["head_seq"] == report.head_seq == 7
    assert (await chain_head.read_published()).checkpoint.seq == 7
    last_ok = (await chain_head.read_state()).last_ok[chain_head.SCOPE_FULL]
    assert last_ok == pytest.approx(report.checked_at.timestamp()), "or the stale alert is silent for a day"


@pytest.mark.asyncio
async def test_a_clean_run_over_part_of_the_chain_is_not_stored_as_the_result(table, events) -> None:
    assert (await chain_watch.verify_now(4)).ok
    assert await chain_watch.last_result() is None and (await chain_head.read_published()).checkpoint is None


@pytest.mark.asyncio
async def test_without_redis_the_last_result_is_this_process_s_last_run_over_the_chain(
    table, events, monkeypatch
) -> None:
    monkeypatch.setattr(chain_head, "get_async_redis_client", AsyncMock(return_value=None))
    await chain_watch.verify_scheduled()
    table.append(2)
    assert (await chain_watch.verify_now(4)).ok
    result = await chain_watch.last_result()
    assert (result["from_seq"], result["head_seq"]) == (1, 5), "the run over a part must not replace it"
    assert result["this_process_only"], "another process may have found a fault since"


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
    report = await chain_watch.verify_scheduled()
    assert report.ok and report.tail_check == integrity.TAIL_UNAVAILABLE and report.rows_checked == 5
    events.assert_not_awaited()
    monkeypatch.setattr(chain_head, "get_async_redis_client", working)
    await chain_watch._record_ok(report, full=True)  # Redis back in time for the write
    assert await chain_head.stored_result() is None and (await chain_head.read_state()).last_ok == {}


@pytest.mark.asyncio
async def test_without_redis_a_break_the_audit_log_names_is_still_reported(table, events, redis, monkeypatch) -> None:
    await chain_watch.verify_scheduled()
    _cut(table)
    await chain_watch.verify_scheduled()
    working = chain_head.get_async_redis_client
    monkeypatch.setattr(chain_head, "get_async_redis_client", AsyncMock(return_value=None))
    report = await chain_watch.verify_scheduled()
    assert not report.ok and _kinds(report) == {(chain.TAIL_TRUNCATED, 5)}
    assert report.tail_check == integrity.TAIL_UNAVAILABLE, "this tail was not compared"
    monkeypatch.setattr(chain_head, "get_async_redis_client", working)
    await redis.flushall()  # it comes back empty, so no failure on record refuses the write
    await chain_watch._record_failed(report, covers_chain=True)
    assert await chain_head.stored_result() is None and (await chain_head.read_state()).last_ok == {}


@pytest.mark.asyncio
async def test_before_the_chain_starts_nothing_is_published(table, events) -> None:
    table.rows.clear()
    report = await chain_watch.verify_scheduled()
    assert report.ok and report.tail_check == integrity.TAIL_NOT_STARTED and await _mark() is None


def test_a_report_lists_a_limited_number_of_findings_and_counts_them_all(monkeypatch) -> None:
    monkeypatch.setattr(integrity, "MAX_LISTED_FINDINGS", 3)
    report = IntegrityReport(ok=True, checked_at=_START)
    report.add(chain.Finding(chain.MAC_INVALID, seq) for seq in range(1, 11))
    report.add_tail([chain.Finding(chain.TAIL_TRUNCATED, 11)], [])
    assert not report.ok and [f.kind for f in report.findings] == [chain.TAIL_TRUNCATED, *[chain.MAC_INVALID] * 3]
    assert integrity.report_summary(report)["finding_counts"] == {chain.MAC_INVALID: 10, chain.TAIL_TRUNCATED: 1}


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
