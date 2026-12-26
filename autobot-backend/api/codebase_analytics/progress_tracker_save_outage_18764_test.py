# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A Redis outage warns once per task, not on every progress update (#18764)."""

import logging
from unittest.mock import MagicMock

import pytest

from api.codebase_analytics import progress_tracker as pt
from autobot_shared.logging_once import reset_log_once

TASK = "task-18764"


class _Redis:
    def __init__(self) -> None:
        self.saved = 0

    async def get(self, key):
        return None

    async def set(self, key, value, ex=None) -> None:
        self.saved += 1


@pytest.fixture
def outage(monkeypatch):
    """A switchable Redis: ``outage.up`` selects a working client or a connection error."""
    log = logging.getLogger("test.progress_tracker.18764")
    monkeypatch.setattr(pt, "logger", log)
    reset_log_once()
    pt._failing_saves.clear()

    class _Switch:
        up = False
        client = _Redis()

    async def _client(**_kwargs):
        if not _Switch.up:
            raise ConnectionError("redis down")
        return _Switch.client

    monkeypatch.setattr(pt, "get_async_redis_client", _client)
    yield _Switch
    reset_log_once()
    pt._failing_saves.clear()


def _messages(caplog, level):
    return [r.getMessage() for r in caplog.records if r.name == "test.progress_tracker.18764" and r.levelno == level]


async def _save(times: int) -> None:
    tasks = {TASK: {"status": "running"}}
    for _ in range(times):
        await pt._save_task_to_redis(TASK, tasks)


@pytest.mark.asyncio
async def test_repeated_failures_in_one_outage_warn_once_with_the_error_text(outage, caplog) -> None:
    with caplog.at_level(logging.DEBUG, logger="test.progress_tracker.18764"):
        await _save(5)

    warnings = _messages(caplog, logging.WARNING)
    assert len(warnings) == 1
    assert TASK in warnings[0] and "redis down" in warnings[0]


@pytest.mark.asyncio
async def test_evicting_the_log_once_cache_mid_outage_does_not_warn_again(outage, caplog) -> None:
    """The bounded log_once cache can evict a key; ``_failing_saves`` still holds the task, so no repeat warning."""
    with caplog.at_level(logging.DEBUG, logger="test.progress_tracker.18764"):
        await _save(1)
        reset_log_once()  # what an eviction does to the task's key
        await _save(3)
        outage.up = True
        await _save(1)
        outage.up = False
        reset_log_once()
        await _save(1)

    assert len(_messages(caplog, logging.WARNING)) == 2  # the outage once, then the later outage once


@pytest.mark.asyncio
async def test_recovery_is_logged_once_and_a_later_outage_warns_again(outage, caplog) -> None:
    with caplog.at_level(logging.DEBUG, logger="test.progress_tracker.18764"):
        await _save(2)
        outage.up = True
        await _save(3)
        outage.up = False
        await _save(2)

    assert len(_messages(caplog, logging.WARNING)) == 2
    assert [m for m in _messages(caplog, logging.INFO) if "recovered" in m] == [
        f"[Task {TASK}] Redis task state save recovered"
    ]
    assert outage.client.saved == 3


@pytest.mark.asyncio
async def test_a_finished_task_leaves_nothing_behind(outage) -> None:
    await _save(2)
    assert pt._failing_saves == {TASK}

    pt._forget_save_failure(TASK)

    assert pt._failing_saves == set()


@pytest.mark.asyncio
async def test_a_cancelled_task_leaves_nothing_behind(outage, monkeypatch) -> None:
    """The user-cancel path ends a task in a terminal state, so its outage record must go too."""
    from api.codebase_analytics.endpoints import indexing as indexing_endpoint

    await _save(2)
    assert pt._failing_saves == {TASK}
    monkeypatch.setattr(indexing_endpoint, "indexing_tasks", {TASK: {"status": "running"}})
    existing = MagicMock()

    response = indexing_endpoint._cancel_active_task(TASK, existing)

    assert response.status_code == 200
    assert pt._failing_saves == set()


@pytest.mark.asyncio
async def test_a_missing_client_is_an_outage_warned_once_then_recovered(outage, caplog) -> None:
    """The connection manager answers an outage with ``None``: it takes the same path as a refused connection."""

    async def _none(**_kwargs):
        return None

    with caplog.at_level(logging.INFO, logger="test.progress_tracker.18764"):
        pt.get_async_redis_client = _none
        await _save(3)
        assert pt._failing_saves == {TASK}
        outage.up = True
        pt.get_async_redis_client = lambda **_kw: _client_up(outage)
        await _save(1)

    warnings = _messages(caplog, logging.WARNING)
    assert len(warnings) == 1 and "Redis client unavailable" in warnings[0]
    assert _messages(caplog, logging.INFO) == [f"[Task {TASK}] Redis task state save recovered"]
    assert pt._failing_saves == set()


async def _client_up(switch):
    return switch.client


@pytest.mark.asyncio
async def test_a_failing_final_save_leaves_no_outage_record(outage) -> None:
    """A terminal task is never saved again, so its failed final save must not leave it in ``_failing_saves``."""
    tasks = {TASK: {"status": "completed"}}

    await pt._save_task_to_redis(TASK, tasks)

    assert pt._failing_saves == set()


@pytest.mark.asyncio
async def test_the_supervisor_drops_its_own_outage_record_when_supervision_ends(monkeypatch) -> None:
    """Its initial save failed in this process; the worker's later saves clear only the worker's set."""
    import asyncio
    from unittest.mock import AsyncMock

    from api.codebase_analytics import subprocess_runner as sr

    async def _failed_save(task_id):
        pt._failing_saves.add(task_id)

    monkeypatch.setattr(sr, "_launch_and_wait", AsyncMock(return_value=(0, None)))
    monkeypatch.setattr(sr, "_record_terminal_if_done", AsyncMock())
    await sr._run_indexing_subprocess("t-sup", "/repo", {}, asyncio.Lock(), dict, _failed_save, MagicMock())
    assert "t-sup" not in pt._failing_saves
