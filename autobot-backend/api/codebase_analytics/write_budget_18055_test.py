# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#18055: a run is not killed by its own watchdog while it saves what it found.

The measured write: 4,364 items in 10 min 37 s, the slowest of two, against a progress window of 300 s and a
default write of 5,000 items. Asserted here: the gap between two reports stays inside the window at that
speed, on every writer; a run whose progress cannot be read is killed; saves never go back; and the readers
and writers of the run record agree on whether a run is gone.
"""

import asyncio
import json
import threading
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from api.codebase_analytics import (
    chromadb_storage,
    file_pipeline,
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


class _SlowStore:
    """A store on a fake clock: a write takes as long as the measured one, and each report is timed."""

    def __init__(self):
        self.now, self.reports = 0.0, [0.0]

    async def upsert(self, **kwargs):
        self.now += len(kwargs["ids"]) / MEASURED_ITEMS_PER_SECOND

    async def report(self, **_kwargs):
        self.reports.append(self.now)

    def longest_silence(self) -> float:
        marks = [*self.reports, self.now]
        return max(later - earlier for earlier, later in zip(marks, marks[1:]))


def _problems(count: int) -> list:
    return [{"type": "smell", "file_path": f"f{i}.py", "line": i} for i in range(count)]


@pytest.mark.asyncio
async def test_no_gap_between_two_progress_reports_reaches_the_watchdog_window():
    """Fails with writes of 5,000, and with a writer that stops reporting."""
    store = _SlowStore()

    await problem_storage._store_problems_batch_to_chromadb(
        store, _problems(9364), 0, source_id="src", progress_callback=store.report
    )

    assert store.longest_silence() < subprocess_runner._SUBPROCESS_PROGRESS_TIMEOUT / 2


@pytest.mark.asyncio
async def test_the_per_file_writer_reports_too():
    store = _SlowStore()
    results = {"all_problems": [], "problems_by_category": {"code": []}}

    await file_pipeline._process_file_problems(
        {"problems": _problems(2000)}, "a.py", results, store, "code", "src", progress_callback=store.report
    )

    assert store.longest_silence() < subprocess_runner._SUBPROCESS_PROGRESS_TIMEOUT / 2


@pytest.mark.asyncio
async def test_two_files_of_one_size_are_two_different_reports():
    progress = AsyncMock()
    results = {"all_problems": [], "problems_by_category": {"code": []}}

    for name in ("a.py", "b.py"):
        await file_pipeline._process_file_problems(
            {"problems": _problems(3)}, name, results, AsyncMock(), "code", "src", progress_callback=progress
        )

    assert [c.kwargs["current"] for c in progress.await_args_list] == [3, 6]


def test_parallel_writes_share_the_window():
    assert write_budget.chunk_within_watchdog(5000, 4) * 4 <= write_budget.chunk_within_watchdog(5000)
    assert write_budget.chunk_within_watchdog(100) == 100  # a smaller configured size is kept


@pytest.mark.asyncio
async def test_embedding_reports_inside_the_window(monkeypatch):
    sizes = []

    async def embed(chunk):
        sizes.append(len(chunk))
        return [[0.0]] * len(chunk)

    monkeypatch.setattr(chromadb_storage, "_generate_batch_embeddings", embed)

    await chromadb_storage._generate_embeddings_with_progress(["d"] * 2000, 2000, AsyncMock())

    assert max(sizes) <= write_budget.chunk_within_watchdog(1000) < 1000


class _SilentWorker:
    """A worker that runs until it is killed."""

    def __init__(self):
        self.returncode = None
        self._exited = asyncio.Event()

    async def wait(self):
        await self._exited.wait()
        return self.returncode

    def kill(self):
        self.returncode = -9
        self._exited.set()


@pytest.mark.asyncio
async def test_a_record_that_can_no_longer_be_read_counts_as_no_progress(monkeypatch):
    """Redis gone while the worker hangs: before, every failed read skipped the idle check."""
    monkeypatch.setattr(subprocess_runner, "_SUBPROCESS_PROGRESS_TIMEOUT", 0.05)
    monkeypatch.setattr(subprocess_runner, "_SUBPROCESS_WATCHDOG_INTERVAL", 0.01)
    states = [{"status": "running", "progress": {"current": 1, "total": 2}}]

    async def load(_task_id):
        return states.pop() if states else None

    monkeypatch.setattr(subprocess_runner, "load_task_from_redis", load)

    assert await asyncio.wait_for(subprocess_runner._wait_with_watchdog(_SilentWorker(), "t"), 5) == -9


class _FakeRedis:
    """The task records as Redis holds them; the first save is slow to land."""

    def __init__(self):
        self.records, self.calls = {}, 0

    async def eval(self, _script, _keys, key, record, *_args):
        self.calls += 1
        if self.calls == 1:
            await asyncio.sleep(0.02)
        self.records[key] = record
        return 1

    async def get(self, key):
        return self.records.get(key)


@pytest.fixture
def redis(monkeypatch):
    store = _FakeRedis()
    monkeypatch.setattr(progress_tracker, "get_async_redis_client", AsyncMock(return_value=store))
    monkeypatch.setattr(progress_tracker, "_SAVE_ORDER", asyncio.Lock(), raising=False)
    return store


@pytest.mark.asyncio
async def test_a_phase_change_reaches_what_the_supervisor_reads(redis, monkeypatch):
    task = {"status": "running", "phases": progress_tracker._initial_phases()}
    monkeypatch.setitem(scanner.indexing_tasks, "t-phase", task)

    scanner._update_task_phase_bound("t-phase", "scan", "running")
    await asyncio.sleep(0.05)

    seen = await progress_tracker.load_task_from_redis("t-phase")
    assert subprocess_runner._progress_snapshot(seen)[3] == "scan"


@pytest.mark.asyncio
async def test_a_slow_older_save_does_not_overwrite_a_newer_one(redis):
    tasks = {"t": {"status": "running", "step": 1}}
    older = asyncio.create_task(progress_tracker._save_task_to_redis("t", tasks))
    await asyncio.sleep(0.005)
    tasks["t"] = {"status": "running", "step": 2}

    await asyncio.gather(older, progress_tracker._save_task_to_redis("t", tasks))

    assert [json.loads(record)["step"] for record in redis.records.values()] == [2]


@pytest.mark.asyncio
async def test_collecting_and_removing_previous_results_report_as_they_go(monkeypatch):
    monkeypatch.setattr(chromadb_storage, "CHROMADB_BATCH_SIZE", 10)
    monkeypatch.setattr("utils.chroma_paging.METADATA_PAGE_SIZE", 10)
    collection = PagedCollection([(f"id-{i}", {"source_id": "src"}, "") for i in range(25)], is_async=True)
    collection.delete = AsyncMock()
    progress = AsyncMock()

    await chromadb_storage._delete_source_documents(collection, "t", "src", progress)

    seen = [(c.kwargs["operation"], c.kwargs["current"]) for c in progress.await_args_list]
    finding, removing = write_budget.COLLECTING_OPERATION, write_budget.REMOVING_OPERATION
    assert seen == [(finding, 0), (finding, 10), (finding, 20), (removing, 10), (removing, 20), (removing, 25)]


@pytest.mark.asyncio
async def test_aggregation_runs_off_the_event_loop(monkeypatch):
    threads = []

    def aggregate(_results):
        threads.append(threading.current_thread())
        return {"all_problems": []}

    monkeypatch.setattr(file_pipeline, "_aggregate_all_results", aggregate)

    await file_pipeline._iterate_and_process_files_parallel([], None, None, None, 0, AsyncMock(return_value=[]))

    assert threads and threads[0] is not threading.main_thread()


def _running_record(monkeypatch, now: datetime, saved_ago: timedelta) -> None:
    """A run older than 35 minutes whose task record was saved ``saved_ago`` before ``now``."""
    started = (now - timedelta(hours=1)).isoformat()
    record = {"latest_run_id": "r", "latest_status": "running", "latest_started_at": started}
    monkeypatch.setattr(run_status, "get_code_collection_async", AsyncMock(return_value=object()))
    monkeypatch.setattr(run_status, "_read", AsyncMock(return_value=record))
    monkeypatch.setattr(run_status, "_write", AsyncMock())
    task = {"status": "running", "updated_at": (now - saved_ago).isoformat()}
    monkeypatch.setattr(progress_tracker, "load_task_from_redis", AsyncMock(return_value=task))


@pytest.mark.asyncio
async def test_a_long_run_that_still_reports_keeps_its_record(monkeypatch):
    """The reader shows it running, and another run's report cannot take the record over."""
    now = datetime.now(tz=timezone.utc)
    _running_record(monkeypatch, now, saved_ago=timedelta(seconds=1))

    assert (await run_status.describe_run_state("src", now=now))["status"] == "running"
    assert await run_status.record_run_finished("src", "other", "completed") is False
    run_status._write.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_run_that_stopped_reporting_is_gone_for_readers_and_writers(monkeypatch):
    now = datetime.now(tz=timezone.utc)
    _running_record(monkeypatch, now, saved_ago=timedelta(hours=1))

    assert (await run_status.describe_run_state("src", now=now))["status"] == "abandoned"
    assert await run_status.record_run_finished("src", "other", "completed") is True
