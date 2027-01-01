# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The schedule check of the autonomous loop: all 5 cron fields, and the runner that asks it.

Day-of-week follows standard cron: 0 = Sunday, 1 = Monday, ..., 6 = Saturday.
"""

import asyncio
import importlib
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import workflow_scheduler
from services.knowledge import autonomous_loop, autonomous_loop_cron

# The ``services`` package is a stub in the backend conftest: ``from services import x`` can answer with a mock.
rag_config = importlib.import_module("services.rag_config")

# 2024-03-15 02:00 UTC is a Friday, 2024-03-17 a Sunday, 2024-03-18 a Monday.
FRIDAY = datetime(2024, 3, 15, 2, 0, tzinfo=timezone.utc)
FIRST_OF_MONTH = datetime(2024, 3, 1, 2, 0, tzinfo=timezone.utc)
SUNDAY = datetime(2024, 3, 17, 4, 0, tzinfo=timezone.utc)
MONDAY_4 = datetime(2024, 3, 18, 4, 0, tzinfo=timezone.utc)
MONDAY_9 = datetime(2024, 3, 18, 9, 0, tzinfo=timezone.utc)


def _set_clock(monkeypatch, moment: datetime) -> None:
    monkeypatch.setattr(autonomous_loop_cron, "datetime", SimpleNamespace(now=lambda tz=None: moment))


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
    ],
)
def test_the_expression_is_matched_against_the_current_utc_time(monkeypatch, cron_expr, moment, expected):
    _set_clock(monkeypatch, moment)
    assert autonomous_loop_cron.cron_matches_now(cron_expr) is expected


@pytest.mark.asyncio
@pytest.mark.parametrize("cron_expr, runs", [("* * * * *", 1), ("abc * * * *", 0)])
async def test_the_loop_runner_fires_a_run_only_on_a_match(monkeypatch, cron_expr, runs):
    """One tick: the runner's sleep ends it."""
    config = SimpleNamespace(autonomous_loop_enabled=True, autonomous_loop_cron=cron_expr)
    run = AsyncMock()
    monkeypatch.setattr(rag_config, "get_rag_config", lambda: config)
    monkeypatch.setattr(autonomous_loop, "run_scheduled_loop", run)
    started = []
    clock = SimpleNamespace(create_task=started.append, sleep=AsyncMock(side_effect=asyncio.CancelledError))
    monkeypatch.setattr(workflow_scheduler, "asyncio", clock)
    llm_service = object()

    with pytest.raises(asyncio.CancelledError):
        await workflow_scheduler._autonomous_loop_runner(llm_service)
    for coroutine in started:
        await coroutine

    assert run.await_count == runs
    if runs:
        run.assert_awaited_once_with(llm_service)
