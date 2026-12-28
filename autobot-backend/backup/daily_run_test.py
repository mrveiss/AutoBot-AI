# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One worker makes the daily knowledge backup, and all of them know how it ended (#24082).

Each of a backend's workers made it, in the same second, into the same file.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import fakeredis
import pytest

from autobot_shared import leader_lease
from autobot_shared.eventually import eventually
from autobot_shared.logging_once import reset_log_once
from backup import daily_run

_DONE = {"status": "success", "facts_count": 3}
_FAILED = {"status": "error", "message": "down"}
_SOON_MS = 100


@pytest.fixture
def redis(monkeypatch):
    fake = fakeredis.aioredis.FakeRedis(decode_responses=True)
    for module in (daily_run, leader_lease):
        monkeypatch.setattr(module, "get_async_redis_client", AsyncMock(return_value=fake))
    monkeypatch.setattr(daily_run, "RETRY_S", 900)  # whatever the host is set to
    return fake


def _lease(worker: str) -> leader_lease.LeaderLease:
    return leader_lease.LeaderLease(daily_run.LEASE_KEY, database="knowledge", worker_id=worker, poll_s=0.01)


def _now() -> datetime:
    return datetime.now(tz=timezone.utc)


async def _within(seconds: float, *work) -> None:
    await asyncio.wait_for(asyncio.gather(*work), timeout=seconds)


async def test_of_four_workers_one_makes_the_backup_and_all_know_of_it(redis) -> None:
    made: list[str] = []

    def _worker(name: str):
        async def _backup():
            made.append(name)
            await asyncio.sleep(0.05)
            return _DONE

        return daily_run.make_daily_backup(due, _backup, _lease(name))

    due = _now()
    await _within(5, *(_worker(name) for name in "abcd"))
    assert len(made) == 1
    last = await daily_run.read_last_run()
    assert (last["due"], last["result"]) == (due.isoformat(), _DONE)
    assert await redis.get(daily_run.LEASE_KEY) is None

    due += timedelta(seconds=1)  # the next one is made again
    await _within(5, _worker("e"))
    assert made[1:] == ["e"]


async def test_another_worker_takes_over_when_the_first_one_is_stopped(redis, monkeypatch) -> None:
    due, begun, second = _now(), asyncio.Event(), AsyncMock(return_value=_DONE)

    async def _never_ends():
        begun.set()
        await asyncio.Event().wait()

    first = asyncio.create_task(daily_run.make_daily_backup(due, _never_ends, _lease("a")))
    await asyncio.wait_for(begun.wait(), timeout=5)
    lease = _lease("b")
    asked = AsyncMock(wraps=lease.hold_or_refresh)
    monkeypatch.setattr(lease, "hold_or_refresh", asked)
    waiting = asyncio.create_task(daily_run.make_daily_backup(due, second, lease))
    await eventually(lambda: asked.await_count >= 2, watch=waiting)  # refused once, and asking again
    second.assert_not_awaited()
    first.cancel()
    await _within(5, waiting)
    second.assert_awaited_once()


async def test_another_worker_takes_over_when_the_first_one_died(redis) -> None:
    await redis.set(daily_run.LEASE_KEY, "dead", px=_SOON_MS)  # nobody renews or releases it
    backup = AsyncMock(return_value=_DONE)
    await _within(5, daily_run.make_daily_backup(_now(), backup, _lease("b")))
    backup.assert_awaited_once()


async def test_a_worker_that_gets_the_lease_too_late_does_not_make_it_again(redis) -> None:
    due, backup = _now(), AsyncMock(return_value=_DONE)
    for _ in range(2):
        await daily_run._make_and_record(due, backup)
    backup.assert_awaited_once()


async def test_a_backup_whose_lease_was_lost_is_made_after_all(redis, monkeypatch) -> None:
    lease, backup, lost = _lease("a"), AsyncMock(return_value=_DONE), [leader_lease.LeaderLeaseLost("a")]
    run = lease.run_while_held

    async def _lost_once(work):
        if lost:
            raise lost.pop()
        return await run(work)

    monkeypatch.setattr(lease, "run_while_held", _lost_once)
    await _within(5, daily_run.make_daily_backup(_now(), backup, lease))
    backup.assert_awaited_once()


async def test_a_backup_that_is_cut_off_is_not_recorded_as_a_failed_one(redis) -> None:
    begun = asyncio.Event()

    async def _ends_as_failed() -> dict:
        try:
            begun.set()
            await asyncio.Event().wait()
        except asyncio.CancelledError:  # as when the unfinished file cannot be removed
            return {"status": "error"}

    task = asyncio.create_task(daily_run._make_and_record(_now(), _ends_as_failed))
    await asyncio.wait_for(begun.wait(), timeout=5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await daily_run.read_last_run() == {}


async def test_a_failed_backup_is_recorded_and_made_again_by_one_worker(redis, monkeypatch) -> None:
    """#24142: the day counted as done, and nobody tried again until the next night."""
    monkeypatch.setattr(daily_run, "RETRY_S", 0.05)
    known: list[dict] = []

    async def _fails_twice() -> dict:
        known.append((await daily_run.read_last_run()).get("result"))
        return _DONE if len(known) == 3 else _FAILED

    due = _now()
    await _within(5, *(daily_run.make_daily_backup(due, _fails_twice, _lease(name)) for name in "ab"))

    assert known == [None, _FAILED, _FAILED], "the status tells of the failure until a backup is made"
    assert (await daily_run.read_last_run())["result"] == _DONE


@pytest.mark.parametrize(("seconds_ago", "made"), [(0, False), (3600, True)])
async def test_a_failed_backup_is_made_again_only_after_the_pause(redis, seconds_ago: int, made: bool) -> None:
    due, backup = _now(), AsyncMock(return_value=_DONE)
    failed_at = (due - timedelta(seconds=seconds_ago)).isoformat()
    record = {"due": due.isoformat(), "at": failed_at, "result": _FAILED}
    await redis.set(daily_run.LAST_RUN_KEY, json.dumps(record))

    assert await daily_run._make_and_record(due, backup) is made

    assert backup.await_count == int(made)


async def test_a_backup_that_failed_before_a_restart_is_made_up(redis) -> None:
    due, backup = _now(), AsyncMock(return_value=_DONE)
    record = {"due": due.isoformat(), "at": (due - timedelta(hours=1)).isoformat(), "result": _FAILED}
    await redis.set(daily_run.LAST_RUN_KEY, json.dumps(record))

    await _workers_start(due, backup)

    backup.assert_awaited_once()


async def test_the_recorded_time_is_the_end_of_the_run_whose_result_is_recorded(redis, monkeypatch) -> None:
    clock = [datetime(2026, 12, 28, 2, tzinfo=timezone.utc)]

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0]

    def _takes_an_hour(result: dict):
        async def _backup() -> dict:
            clock[0] += timedelta(hours=1)
            return result

        return _backup

    monkeypatch.setattr(daily_run, "datetime", _Clock)
    for day, result in ((28, _DONE), (29, {"status": "error", "message": "disk full"})):
        clock[0] = datetime(2026, 12, day, 2, tzinfo=timezone.utc)
        await _within(5, daily_run._make_and_record(clock[0], _takes_an_hour(result)))
        last = await daily_run.read_last_run()
        assert (last["at"], last["result"]) == (f"2026-12-{day}T03:00:00+00:00", result)


def _cannot_record(redis, monkeypatch) -> None:
    write = redis.set

    async def _set(key, *args, **kwargs):
        if key == daily_run.LAST_RUN_KEY:
            raise ConnectionError("gone")
        return await write(key, *args, **kwargs)

    monkeypatch.setattr(redis, "set", _set)


async def test_a_failure_that_cannot_be_recorded_is_followed_by_the_pause_all_the_same(redis, monkeypatch) -> None:
    _cannot_record(redis, monkeypatch)
    monkeypatch.setattr(daily_run, "RETRY_S", 0.2)
    clock, at = asyncio.get_running_loop().time, []

    async def _fails_once() -> dict:
        at.append(clock())
        return _FAILED if len(at) == 1 else _DONE

    await _within(5, daily_run.make_daily_backup(_now(), _fails_once, _lease("a")))
    assert len(at) == 2 and at[1] - at[0] >= 0.15, "the lease is free again after 0.01 s"


async def test_the_pause_ends_when_the_next_backup_is_due(redis) -> None:
    due, backup = _now() - timedelta(days=1) + timedelta(seconds=0.2), AsyncMock(return_value=_FAILED)
    await _within(5, daily_run.make_daily_backup(due, backup, _lease("a")))
    backup.assert_awaited_once()


async def test_a_backup_that_cannot_be_recorded_is_not_made_again_by_the_same_worker(redis, monkeypatch) -> None:
    _cannot_record(redis, monkeypatch)
    backup = AsyncMock(return_value=_DONE)
    await _within(5, daily_run.make_daily_backup(_now(), backup, _lease("a")))
    backup.assert_awaited_once()


async def test_without_redis_no_worker_makes_one_and_the_last_run_is_not_known(monkeypatch) -> None:
    asked = AsyncMock(return_value=None)
    for module in (daily_run, leader_lease):
        monkeypatch.setattr(module, "get_async_redis_client", asked)
    backup, a_day_ago = AsyncMock(return_value=_DONE), _now() - timedelta(days=1)
    await _within(5, daily_run.make_daily_backup(a_day_ago + timedelta(seconds=0.5), backup, _lease("a")))
    asked.assert_awaited()
    backup.assert_not_awaited()
    with pytest.raises(ConnectionError):
        await daily_run.read_last_run()


async def _workers_start(due: datetime, backup) -> None:
    await _within(5, *(daily_run.make_up_missed_backup(due, backup, _lease(name)) for name in "ab"))


async def test_a_missed_backup_is_made_up_by_one_worker_when_they_start(redis) -> None:
    """The backend was down, or restarting, when it was due: the record names the one of the night before."""
    due, backup = _now(), AsyncMock(return_value=_DONE)
    await daily_run.make_daily_backup(due - timedelta(days=1) + timedelta(seconds=5), backup, _lease("a"))
    backup.reset_mock()

    await _workers_start(due, backup)

    backup.assert_awaited_once()
    assert (await daily_run.read_last_run())["due"] == due.isoformat()


async def test_a_start_after_a_night_with_a_backup_makes_none(redis) -> None:
    due, backup = _now(), AsyncMock(return_value=_DONE)
    await daily_run.make_daily_backup(due, backup, _lease("a"))
    backup.reset_mock()

    await _workers_start(due, backup)
    await _workers_start(due - timedelta(hours=3), backup)  # the scheduled hour was changed since

    backup.assert_not_awaited()


async def test_a_system_that_never_made_one_makes_none_when_it_starts(redis) -> None:
    backup = AsyncMock(return_value=_DONE)

    await _workers_start(_now(), backup)

    backup.assert_not_awaited()
    assert await daily_run.read_last_run() == {}


_NO_MOMENT = ['{"result": {}}', '{"due": null}', '{"due": "yesterday"}', '{"due": "2026-12-28"}']
_UNREADABLE = ['{"due": "2026-12-28T02:', "[]", "7", "null"]


@pytest.mark.parametrize("record", _NO_MOMENT + _UNREADABLE)
async def test_a_record_that_names_no_moment_does_not_stop_the_backup(redis, record) -> None:
    due, backup = _now(), AsyncMock(return_value=_DONE)
    await redis.set(daily_run.LAST_RUN_KEY, record)

    await _within(5, daily_run.make_daily_backup(due, backup, _lease("a")))

    backup.assert_awaited_once()
    assert (await daily_run.read_last_run())["due"] == due.isoformat()


@pytest.mark.parametrize("record", _UNREADABLE)
async def test_an_unreadable_record_counts_as_none_and_is_reported_once(redis, monkeypatch, record) -> None:
    logged = MagicMock()
    monkeypatch.setattr(daily_run.logger, "log", logged)
    reset_log_once(daily_run.logger)
    await redis.set(daily_run.LAST_RUN_KEY, record)

    assert [await daily_run.read_last_run() for _ in range(3)] == [{}, {}, {}]

    logged.assert_called_once()

    await redis.delete(daily_run.LAST_RUN_KEY)
    await daily_run.read_last_run()
    await redis.set(daily_run.LAST_RUN_KEY, record)
    await daily_run.read_last_run()
    assert logged.call_count == 2, "a record that was readable in between is reported again"
