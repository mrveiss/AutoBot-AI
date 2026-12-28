# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The daily knowledge backup goes on after the last day of a month (#24077).

The next run was found by adding one to the day of the month. On the 31st that raised, outside the
loop's ``try``: the task ended, and no backup ran again until the backend was restarted, while the
status went on saying "running".
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backup import scheduler as module
from backup.scheduler import BackupScheduler


def _utc(*parts: int) -> datetime:
    return datetime(*parts, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def last_run(monkeypatch) -> dict:
    """What the workers share about the last run; empty before the first one."""
    record: dict = {}

    async def _read() -> dict:
        return record

    monkeypatch.setattr(module, "read_last_run", _read)
    return record


@pytest.fixture(autouse=True)
def made_up(monkeypatch) -> list[datetime]:
    """The moments whose backup the loop asked to be made up at its start."""
    asked: list[datetime] = []

    async def _make_up(due: datetime, backup) -> None:
        asked.append(due)

    monkeypatch.setattr(module, "make_up_missed_backup", _make_up)
    return asked


@pytest.mark.parametrize(
    "now, expected",
    [
        (_utc(2026, 12, 28, 1, 59), _utc(2026, 12, 28, 2)),
        (_utc(2026, 12, 28, 2, 0), _utc(2026, 12, 29, 2)),
        (_utc(2026, 11, 30, 2, 5), _utc(2026, 12, 1, 2)),
        (_utc(2026, 12, 31, 23, 59), _utc(2027, 1, 1, 2)),
        (_utc(2028, 2, 28, 3), _utc(2028, 2, 29, 2)),
    ],
)
def test_the_next_run_is_the_next_time_the_clock_shows_the_hour(now: datetime, expected: datetime) -> None:
    assert module._next_run(now, 2) == expected


class _LastDayOfTheMonth(datetime):
    @classmethod
    def now(cls, tz=None):
        return _utc(2026, 12, 31, 2, 0, 7)


async def test_the_loop_and_the_status_work_on_the_last_day_of_a_month(monkeypatch, made_up) -> None:
    waits: list[float] = []
    made: list[datetime] = []
    ran = asyncio.Event()

    async def _sleep(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) > 1:
            await asyncio.Event().wait()  # the second wait is the one after a run: stay in it

    async def _make(due: datetime, backup) -> None:
        made.append(due)
        ran.set()

    monkeypatch.setattr(module, "datetime", _LastDayOfTheMonth)
    monkeypatch.setattr(module.asyncio, "sleep", _sleep)
    monkeypatch.setattr(module, "make_daily_backup", _make)
    scheduler = BackupScheduler()
    scheduler._schedule_hour = 2
    await scheduler.start()
    await asyncio.wait_for(ran.wait(), timeout=5)

    status = await scheduler.get_status()
    assert (status["status"], status["next_run_at"]) == ("running", "2027-01-01T02:00:00+00:00")
    await scheduler.stop()
    assert waits == [24 * 3600 - 7, 48 * 3600 - 7]  # until the next run, and until the one after it
    assert made == [_utc(2027, 1, 1, 2)]
    assert made_up == [_utc(2026, 12, 31, 2)]  # once, at the start: the one that was due last
    assert (await scheduler.get_status())["status"] == "stopped"


async def test_a_day_without_a_backup_does_not_cost_the_next_one(monkeypatch) -> None:
    clock = [_utc(2026, 12, 28, 1)]
    made: list[datetime] = []

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0]

    async def _sleep(seconds: float) -> None:
        clock[0] += timedelta(seconds=seconds)

    async def _gives_up_after_a_day(due: datetime, backup) -> None:
        made.append(due)
        clock[0] = due + timedelta(days=1, seconds=1)
        scheduler._running = len(made) < 3

    monkeypatch.setattr(module, "datetime", _Clock)
    monkeypatch.setattr(module.asyncio, "sleep", _sleep)
    monkeypatch.setattr(module, "make_daily_backup", _gives_up_after_a_day)
    scheduler = BackupScheduler()
    scheduler._schedule_hour, scheduler._running = 2, True
    await scheduler._loop()
    assert made == [_utc(2026, 12, day, 2) for day in (28, 29, 30)]


async def test_a_loop_that_died_is_not_running_and_can_be_started_again(monkeypatch) -> None:
    async def _dies(self: BackupScheduler) -> None:
        return None

    async def _waits(self: BackupScheduler) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(BackupScheduler, "_loop", _dies)
    scheduler = BackupScheduler()
    await scheduler.start()
    await scheduler._task
    assert (await scheduler.get_status())["status"] == "stopped"

    monkeypatch.setattr(BackupScheduler, "_loop", _waits)
    await scheduler.start()
    second = scheduler._task
    assert (await scheduler.get_status())["status"] == "running"
    await scheduler.start()
    assert scheduler._task is second  # one that runs is not started twice
    await scheduler.stop()


async def test_the_status_tells_of_the_last_run_of_any_worker(last_run) -> None:
    status = await BackupScheduler().get_status()
    assert (status["last_backup_at"], status["last_backup_result"]) == (None, None)
    last_run.update(at="2026-12-28T02:00:09+00:00", result={"status": "success"})
    status = await BackupScheduler().get_status()
    assert status["last_backup_at"] == "2026-12-28T02:00:09+00:00"
    assert status["last_backup_result"] == {"status": "success"}


async def test_a_backup_that_raises_is_a_failed_one(monkeypatch) -> None:
    import knowledge._composed as composed

    async def _no_knowledge_base():
        raise RuntimeError("the store is down")

    monkeypatch.setattr(composed, "get_knowledge_base", _no_knowledge_base)
    result = await BackupScheduler()._run_backup()
    assert result["status"] == "error" and "store" not in result["message"], "the status route shows this message"


async def test_the_route_answers_with_the_status_of_the_scheduler(last_run) -> None:
    from api.system import get_backup_status

    last_run["result"] = {"status": "success"}
    state = SimpleNamespace(backup_scheduler=BackupScheduler())
    answer = await get_backup_status(request=SimpleNamespace(app=SimpleNamespace(state=state)), _=None)
    assert (answer["status"], answer["last_backup_result"]) == ("stopped", {"status": "success"})


async def test_a_backup_that_falls_due_while_a_missed_one_is_made_up_is_made(monkeypatch) -> None:
    """Making one up can last past the hour of the next one, which must not be put off by a day."""
    clock = [_utc(2026, 12, 31, 1, 50)]
    made: list[datetime] = []
    ran = asyncio.Event()

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0]

    async def _make_up(due: datetime, backup) -> None:
        clock[0] = _utc(2026, 12, 31, 2, 30)

    async def _make(due: datetime, backup) -> None:
        made.append(due)
        ran.set()
        await asyncio.Event().wait()  # one round is enough

    monkeypatch.setattr(module, "datetime", _Clock)
    monkeypatch.setattr(module.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(module, "make_up_missed_backup", _make_up)
    monkeypatch.setattr(module, "make_daily_backup", _make)
    scheduler = BackupScheduler()
    scheduler._schedule_hour = 2
    await scheduler.start()
    await asyncio.wait_for(ran.wait(), timeout=5)
    await scheduler.stop()

    assert made == [_utc(2026, 12, 31, 2)]
