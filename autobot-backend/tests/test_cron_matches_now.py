# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The schedule of the autonomous loop, asked through the runner that fires on it (#4680, #24480).

Day-of-week follows standard cron: 0 = Sunday, 1 = Monday, ..., 6 = Saturday.
"""

import asyncio
import importlib
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import workflow_scheduler
from autobot_shared.async_compat import pending_background_tasks
from services.knowledge import autonomous_loop

# The ``services`` package is a stub in the backend conftest: ``from services import x`` can answer with a mock.
rag_config = importlib.import_module("services.rag_config")

# 2024-03-15 02:00 UTC is a Friday, 2024-03-17 a Sunday, 2024-03-18 a Monday.
FRIDAY = datetime(2024, 3, 15, 2, 0, tzinfo=timezone.utc)
FRIDAY_0205 = datetime(2024, 3, 15, 2, 5, tzinfo=timezone.utc)
FRIDAY_0207 = datetime(2024, 3, 15, 2, 7, tzinfo=timezone.utc)
FIRST_OF_MONTH = datetime(2024, 3, 1, 2, 0, tzinfo=timezone.utc)
SUNDAY = datetime(2024, 3, 17, 4, 0, tzinfo=timezone.utc)
MONDAY_4 = datetime(2024, 3, 18, 4, 0, tzinfo=timezone.utc)
MONDAY_9 = datetime(2024, 3, 18, 9, 0, tzinfo=timezone.utc)


def _runs_of_the_loop() -> list:
    return [task for task in pending_background_tasks() if task.get_name() == "autonomous_loop_run"]


async def _tick(monkeypatch, config, moments: list, run) -> None:
    """One runner tick per moment; the sleep after the last one ends the runner."""
    clock = iter(moments)
    sleeps = [None] * (len(moments) - 1) + [asyncio.CancelledError()]
    monkeypatch.setattr(rag_config, "get_rag_config", lambda: config)
    monkeypatch.setattr(autonomous_loop, "run_scheduled_loop", run)
    monkeypatch.setattr(workflow_scheduler, "datetime", SimpleNamespace(now=lambda tz=None: next(clock)))
    monkeypatch.setattr(workflow_scheduler, "asyncio", SimpleNamespace(sleep=AsyncMock(side_effect=sleeps)))

    with pytest.raises(asyncio.CancelledError):
        await workflow_scheduler._autonomous_loop_runner("llm")


async def _runs(monkeypatch, cron_expr: str, *moments: datetime) -> int:
    config = SimpleNamespace(autonomous_loop_enabled=True, autonomous_loop_cron=cron_expr)
    run = AsyncMock()
    await _tick(monkeypatch, config, list(moments), run)
    await asyncio.gather(*_runs_of_the_loop())
    return run.await_count


@pytest.mark.parametrize(
    "cron_expr, moment, expected",
    [
        ("* * * * *", FRIDAY, True),
        ("0 2 * * *", FRIDAY, True),
        ("0 2 *", FRIDAY, False),
        ("", FRIDAY, False),
        ("abc * * * *", FRIDAY, False),
        ("30 2 * * *", FRIDAY, False),
        ("0 5 * * *", FRIDAY, False),
        ("0 2 15 * *", FRIDAY, True),
        ("0 2 1 * *", FRIDAY, False),
        ("0 2 1 * *", FIRST_OF_MONTH, True),
        ("0 2 15 3 *", FRIDAY, True),
        ("0 2 15 4 *", FRIDAY, False),
        ("0 2 16 3 *", FRIDAY, False),
        ("0 2 * * 5", FRIDAY, True),
        ("0 4 * * 0", SUNDAY, True),
        ("0 9 * * 1", MONDAY_9, True),
        ("0 2 * * 1", FRIDAY, False),
        ("0 2 * * 0", FRIDAY, False),
        ("0 2 15 3 5", FRIDAY, True),
        ("0 2 15 3 4", FRIDAY, False),
        ("0 4 * * 0", MONDAY_4, False),
        # A day of month and a weekday must both match, as for triggers (``day_or=False``).
        ("0 2 1 * 5", FRIDAY, False),
        ("0,30 2 * * *", FRIDAY, True),
        ("0 1-3 * * *", FRIDAY, True),
        ("0 3-5 * * *", FRIDAY, False),
        ("*/5 * * * *", FRIDAY_0205, True),
        ("*/5 * * * *", FRIDAY_0207, False),
    ],
)
@pytest.mark.asyncio
async def test_the_expression_is_matched_against_the_current_utc_time(monkeypatch, cron_expr, moment, expected):
    assert await _runs(monkeypatch, cron_expr, moment) == int(expected)


@pytest.mark.asyncio
@pytest.mark.parametrize("cron_expr, runs", [("* * * * *", 1), ("abc * * * *", 0)])
async def test_the_loop_runner_fires_a_run_only_on_a_match(monkeypatch, cron_expr, runs):
    config = SimpleNamespace(autonomous_loop_enabled=True, autonomous_loop_cron=cron_expr)
    run = AsyncMock()
    await _tick(monkeypatch, config, [FRIDAY], run)
    await asyncio.gather(*_runs_of_the_loop())

    assert run.await_count == runs
    if runs:
        run.assert_awaited_once_with("llm")


@pytest.mark.asyncio
async def test_a_daily_schedule_fires_on_each_day(monkeypatch):
    assert await _runs(monkeypatch, "0 2 * * *", FRIDAY, FRIDAY + timedelta(days=1)) == 2


@pytest.mark.asyncio
async def test_two_ticks_within_one_minute_fire_once(monkeypatch):
    ticks = (FRIDAY + timedelta(seconds=29), FRIDAY + timedelta(seconds=59))

    assert await _runs(monkeypatch, "0 2 * * *", *ticks) == 1


@pytest.mark.asyncio
async def test_an_unreadable_expression_is_reported_once_when_loaded_and_never_fires(monkeypatch):
    log = MagicMock()
    monkeypatch.setattr(rag_config, "logger", log)
    config = rag_config.RAGConfig(autonomous_loop_enabled=True, autonomous_loop_cron="abc * * * *")
    run = AsyncMock()

    await _tick(monkeypatch, config, [FRIDAY + timedelta(seconds=30 * n) for n in range(3)], run)

    run.assert_not_awaited()
    log.warning.assert_called_once()
    assert "schedule.invalid_cron" in log.warning.call_args.args


@pytest.mark.asyncio
async def test_a_started_run_is_held_until_it_ends(monkeypatch):
    release = asyncio.Event()

    async def run(_llm_service):
        await release.wait()

    config = SimpleNamespace(autonomous_loop_enabled=True, autonomous_loop_cron="* * * * *")
    await _tick(monkeypatch, config, [FRIDAY], run)
    held = _runs_of_the_loop()

    assert len(held) == 1 and not held[0].done()
    release.set()
    await held[0]
    await asyncio.sleep(0)  # the done callback that releases the task
    assert _runs_of_the_loop() == []
