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
from unittest.mock import AsyncMock, MagicMock

import pytest

from api.codebase_analytics import (
    chromadb_storage,
    file_pipeline,
    problem_storage,
    progress_tracker,
    run_status,
    scanner,
    stats_aggregation,
    subprocess_runner,
    write_budget,
)
from autobot_shared.eventually import eventually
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
async def test_embedding_reports_between_chunks(monkeypatch):
    size = write_budget.chunk_within_watchdog(1000)
    events = []

    async def embed(chunk):
        events.append(("embedded", len(chunk)))
        return [[0.0]] * len(chunk)

    async def report(**kwargs):
        events.append(("reported", kwargs["current"]))

    monkeypatch.setattr(chromadb_storage, "_generate_batch_embeddings", embed)

    await chromadb_storage._generate_embeddings_with_progress(["d"] * (2 * size), 2 * size, report)

    assert size < 1000
    assert events == [("embedded", size), ("reported", size), ("embedded", size), ("reported", 2 * size)]


@pytest.mark.asyncio
async def test_batches_finishing_out_of_order_never_move_progress_back():
    tasks = {"t": {"batches": {"completed_batches": 0}}}
    progress, lock = AsyncMock(), asyncio.Lock()

    for batch_num in (2, 1):
        await chromadb_storage._record_batch_progress("t", batch_num, 2, 250, 500, progress, MagicMock(), lock, tasks)

    assert [call.kwargs["current"] for call in progress.await_args_list] == [250, 500]
    assert tasks["t"]["batches"]["completed_batches"] == 2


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

    def finish(self):
        self.returncode = 0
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
    """The task records as Redis holds them; a test may hold the first save back until ``release`` is set."""

    def __init__(self):
        self.records, self.calls = {}, 0
        self.first_begun, self.release = asyncio.Event(), asyncio.Event()
        self.release.set()

    async def eval(self, _script, _keys, key, record, *_args):
        self.calls += 1
        if self.calls == 1:
            self.first_begun.set()
            await self.release.wait()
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
    await eventually(lambda: redis.records)

    seen = await progress_tracker.load_task_from_redis("t-phase")
    assert subprocess_runner._progress_snapshot(seen)[3] == "scan"


@pytest.mark.asyncio
async def test_a_slow_older_save_does_not_overwrite_a_newer_one(redis):
    tasks = {"t": {"status": "running", "step": 1}}
    redis.release.clear()
    older = asyncio.create_task(progress_tracker._save_task_to_redis("t", tasks))
    await redis.first_begun.wait()
    tasks["t"] = {"status": "running", "step": 2}
    newer = asyncio.create_task(progress_tracker._save_task_to_redis("t", tasks))
    await asyncio.sleep(0)  # the newer save runs as far as it can: done, or waiting for the older one

    redis.release.set()
    await asyncio.gather(older, newer)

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


@pytest.mark.asyncio
async def test_a_long_aggregation_reports_as_it_goes(monkeypatch):
    """#18055: the aggregation reported nothing while it ran, so a large project looked stalled."""
    monkeypatch.setattr(stats_aggregation, "AGGREGATION_REPORT_EVERY", 2)
    results = [MagicMock(was_processed=False, was_skipped_unchanged=False) for _ in range(5)]
    progress = AsyncMock()

    await file_pipeline._iterate_and_process_files_parallel(
        [], None, None, progress, 5, AsyncMock(return_value=results)
    )

    seen = [(c.kwargs["operation"], c.kwargs["current"]) for c in progress.await_args_list]
    assert seen == [("Aggregating results", 0), ("Aggregating results", 2), ("Aggregating results", 4)]


def _running_record(monkeypatch, now: datetime, saved_ago: timedelta) -> None:
    """A run older than 35 minutes whose task record was saved ``saved_ago`` before ``now``."""
    started = (now - timedelta(hours=1)).isoformat()
    record = {"latest_run_id": "r", "latest_status": "running", "latest_started_at": started}
    monkeypatch.setattr(run_status, "get_run_collection_async", AsyncMock(return_value=object()))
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


@pytest.mark.asyncio
async def test_a_missing_task_record_means_gone_only_after_the_progress_window(monkeypatch):
    """An outage leaves it to the run's age; Redis answering "no record" does not."""
    now = datetime.now(tz=timezone.utc)
    _running_record(monkeypatch, now, saved_ago=timedelta(seconds=1))
    missing = AsyncMock(return_value={})
    monkeypatch.setattr(progress_tracker, "load_task_from_redis", missing)

    just_started = now - timedelta(minutes=59)
    assert (await run_status.describe_run_state("src", now=just_started))["status"] == "running"
    assert (await run_status.describe_run_state("src", now=now))["status"] == "abandoned"

    missing.return_value = None
    assert (await run_status.describe_run_state("src", now=now))["status"] == "running"


@pytest.mark.asyncio
async def test_a_run_that_keeps_reporting_outlasts_the_old_30_minute_limit(monkeypatch):
    """The real default limit scaled so 10 hours are a second: the old 30 minutes would be 0.05 s."""
    scaled = subprocess_runner._SUBPROCESS_HARD_TIMEOUT / 36000
    monkeypatch.setattr(subprocess_runner, "_SUBPROCESS_HARD_TIMEOUT", scaled)
    monkeypatch.setattr(subprocess_runner, "_SUBPROCESS_PROGRESS_TIMEOUT", 5)
    monkeypatch.setattr(subprocess_runner, "_SUBPROCESS_WATCHDOG_INTERVAL", 0.01)
    worker, ticks = _SilentWorker(), iter(range(20))  # 20 checks take at least 0.2 s

    async def load(_task_id):
        current = next(ticks, None)
        if current is None:
            worker.finish()
            return {"status": "completed"}
        return {"status": "running", "progress": {"current": current, "total": 20}}

    monkeypatch.setattr(subprocess_runner, "load_task_from_redis", load)
    reasons: list[str] = []

    rc = await asyncio.wait_for(subprocess_runner._wait_for_exit(worker, "t", None, reasons), 10)

    assert (rc, reasons) == (0, [])


@pytest.mark.asyncio
async def test_a_worker_that_saved_its_outcome_and_hangs_is_ended_and_the_outcome_stands(monkeypatch):
    monkeypatch.setattr(subprocess_runner, "_SUBPROCESS_PROGRESS_TIMEOUT", 0.05)
    monkeypatch.setattr(subprocess_runner, "_SUBPROCESS_WATCHDOG_INTERVAL", 0.01)
    monkeypatch.setattr(subprocess_runner, "load_task_from_redis", AsyncMock(return_value={"status": "completed"}))
    mark_failed = MagicMock()

    rc = await asyncio.wait_for(subprocess_runner._wait_with_watchdog(_SilentWorker(), "t"), 5)
    await subprocess_runner._handle_subprocess_crash("t", rc, mark_failed, AsyncMock())

    assert rc == -9
    mark_failed.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("record", [{"status": "running", "progress": "invalid"}, ["not", "a", "record"]])
async def test_a_damaged_record_counts_as_no_progress(monkeypatch, record):
    monkeypatch.setattr(subprocess_runner, "_SUBPROCESS_PROGRESS_TIMEOUT", 0.05)
    monkeypatch.setattr(subprocess_runner, "_SUBPROCESS_WATCHDOG_INTERVAL", 0.01)
    monkeypatch.setattr(subprocess_runner, "load_task_from_redis", AsyncMock(return_value=record))

    assert await asyncio.wait_for(subprocess_runner._wait_with_watchdog(_SilentWorker(), "t"), 5) == -9
