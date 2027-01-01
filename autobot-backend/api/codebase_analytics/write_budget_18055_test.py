# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#18055: a run is not killed by its own watchdog while it saves what it found.

The measured write: 4,364 items in 10 min 37 s, the slowest of two, against a progress window of 300 s and a
default write of 5,000 items. Asserted here: one write fits the window at that speed, the hard timeout follows
the number of items announced, a hang is still killed, and phase changes and deletes are visible.
"""

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest

from api.codebase_analytics import (
    chromadb_storage,
    problem_storage,
    progress_tracker,
    run_status,
    scanner,
    subprocess_runner,
    write_budget,
)
from tests.fixtures.paged_collection import PagedCollection

#: Items a second of the slowest write observed on an installation.
MEASURED_ITEMS_PER_SECOND = 4364 / 637


@pytest.mark.asyncio
async def test_no_gap_between_two_progress_reports_reaches_the_watchdog_window():
    """The boundary: at the measured speed, every write of a run this size ends inside the window."""
    collection = AsyncMock()
    problems = [{"type": "smell", "file_path": f"f{i}.py", "line": i} for i in range(9364)]

    await problem_storage._store_problems_batch_to_chromadb(collection, problems, 0, source_id="src")

    longest = max(len(call.kwargs["ids"]) for call in collection.upsert.await_args_list)
    assert longest / MEASURED_ITEMS_PER_SECOND < subprocess_runner._SUBPROCESS_PROGRESS_TIMEOUT / 2


def test_parallel_writes_share_the_window():
    assert write_budget.chunk_within_watchdog(5000, 4) * 4 <= write_budget.chunk_within_watchdog(5000)
    assert write_budget.chunk_within_watchdog(100) == 100  # a smaller configured size is kept


class _Worker:
    """A worker that runs until killed, or until ``finish`` is called."""

    def __init__(self):
        self.returncode = None
        self._exited = asyncio.Event()

    async def wait(self):
        await self._exited.wait()
        return self.returncode

    def kill(self):
        self.returncode = -9
        self._exited.set()

    def finish(self):
        self.returncode = 0
        self._exited.set()


def _writing(current: int, total: int) -> dict:
    return {"status": "running", "progress": {"operation": "Storing problems", "current": current, "total": total}}


def _limits(monkeypatch, hard: float, stale: float) -> None:
    monkeypatch.setattr(subprocess_runner, "_SUBPROCESS_HARD_TIMEOUT", hard)
    monkeypatch.setattr(subprocess_runner, "_SUBPROCESS_PROGRESS_TIMEOUT", stale)
    monkeypatch.setattr(subprocess_runner, "_SUBPROCESS_WATCHDOG_INTERVAL", 0.01)


@pytest.mark.asyncio
async def test_a_run_still_writing_outlasts_the_hard_timeout(monkeypatch):
    _limits(monkeypatch, hard=0.2, stale=5)
    worker, ticks = _Worker(), iter(range(1, 41))

    async def load(_task_id):
        current = next(ticks, None)
        if current is None:
            worker.finish()
            return {"status": "completed"}
        return _writing(current, 1000)

    monkeypatch.setattr(subprocess_runner, "load_task_from_redis", load)
    reasons: list[str] = []

    rc = await asyncio.wait_for(subprocess_runner._wait_for_exit(worker, "t", None, reasons), 10)

    assert (rc, reasons) == (0, [])  # 40 checks take at least 0.4 s, twice the hard timeout


@pytest.mark.asyncio
async def test_a_hang_during_a_write_is_still_killed(monkeypatch):
    _limits(monkeypatch, hard=0.2, stale=0.05)
    monkeypatch.setattr(subprocess_runner, "load_task_from_redis", AsyncMock(return_value=_writing(1, 100_000)))
    reasons: list[str] = []

    rc = await asyncio.wait_for(subprocess_runner._wait_for_exit(_Worker(), "t", None, reasons), 10)

    assert rc == -9
    assert "progress watchdog" in reasons[0]


@pytest.mark.asyncio
async def test_a_phase_change_reaches_the_supervisor(monkeypatch):
    save = AsyncMock()
    monkeypatch.setattr(scanner, "_save_task_to_redis_bound", save)
    monkeypatch.setitem(scanner.indexing_tasks, "t-phase", {"phases": progress_tracker._initial_phases()})

    scanner._update_task_phase_bound("t-phase", "scan", "running")
    scanner._update_task_phase_bound("t-phase", "scan", "running")  # no change, no second save
    await asyncio.sleep(0)

    save.assert_awaited_once_with("t-phase")


@pytest.mark.asyncio
async def test_removing_previous_results_reports_each_batch(monkeypatch):
    monkeypatch.setattr(chromadb_storage, "CHROMADB_BATCH_SIZE", 10)
    collection = PagedCollection([(f"id-{i}", {"source_id": "src"}, "") for i in range(25)], is_async=True)
    collection.delete = AsyncMock()
    progress = AsyncMock()

    await chromadb_storage._delete_source_documents(collection, "t", "src", progress)

    assert [call.kwargs["current"] for call in progress.await_args_list] == [10, 20, 25]


@pytest.mark.asyncio
async def test_a_long_run_that_still_reports_is_not_shown_as_abandoned(monkeypatch):
    now = datetime(2027, 1, 1, 12, tzinfo=timezone.utc)
    record = {"latest_run_id": "r", "latest_status": "running", "latest_started_at": "2027-01-01T00:00:00+00:00"}
    monkeypatch.setattr(run_status, "get_code_collection_async", AsyncMock(return_value=object()))
    monkeypatch.setattr(run_status, "_read", AsyncMock(return_value=record))
    task = {"status": "running", "updated_at": now.isoformat()}
    monkeypatch.setattr(progress_tracker, "load_task_from_redis", AsyncMock(return_value=task))

    assert (await run_status.describe_run_state("src", now=now))["status"] == "running"

    task["updated_at"] = record["latest_started_at"]
    assert (await run_status.describe_run_state("src", now=now))["status"] == "abandoned"
