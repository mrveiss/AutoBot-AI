# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Tests for analytics Celery tasks — enqueue → run → result-backend cycle (GH#6505).

Uses Celery's eager mode (CELERY_TASK_ALWAYS_EAGER=True) so tasks execute
synchronously in-process without a broker or result backend.
"""

from unittest.mock import MagicMock, patch

import pytest

_EAGER_CONF_KEYS = ("task_always_eager", "task_eager_propagates", "task_store_eager_result")


@pytest.fixture(autouse=True)
def celery_eager():
    """Force Celery to run tasks synchronously (no broker needed).

    #11606: ``task_store_eager_result`` makes the terminal SUCCESS/FAILURE
    state overwrite the intermediate PROGRESS meta that ``update_state``
    writes to the shared ``cache+memory://`` backend — without it a fresh
    ``AsyncResult(id)`` reads the stale PROGRESS meta and reports "running".
    Teardown restores the prior config and wipes the backend cache so no
    result state bleeds between tests.
    """
    from celery_app import celery_app

    previous = {key: getattr(celery_app.conf, key, False) for key in _EAGER_CONF_KEYS}
    celery_app.conf.task_always_eager = True
    celery_app.conf.task_eager_propagates = True
    celery_app.conf.task_store_eager_result = True
    yield
    for key, value in previous.items():
        setattr(celery_app.conf, key, value)
    backend_cache = getattr(getattr(celery_app.backend, "client", None), "cache", None)
    if backend_cache is not None:
        backend_cache.clear()


class TestRunDashboardAnalysis:
    """Enqueue → run → result-backend cycle for run_dashboard_analysis."""

    def _make_fake_gather_result(self):
        """Return lightweight stubs for all asyncio.gather branches."""
        health = {"cpu": 0.1}
        perf = {"latency_ms": 5}
        comm = {"agents": []}
        usage = {"sessions": 0}
        trends = {"direction": "flat"}
        return health, perf, comm, usage, trends

    @patch("tasks.analytics_tasks._run_async")
    def test_enqueue_run_result(self, mock_run_async):
        """Task returns a result envelope with started_at and completed_at."""
        expected_result = {
            "timestamp": "2026-01-01T00:00:00+00:00",
            "system_health": {},
            "performance_metrics": {},
            "communication_patterns": {},
            "code_analysis_status": {},
            "usage_statistics": {},
            "realtime_metrics": {},
            "trends": {},
        }
        mock_run_async.return_value = expected_result

        from tasks.analytics_tasks import run_dashboard_analysis

        result = run_dashboard_analysis.delay()

        assert result.successful()
        payload = result.get()
        assert payload["result"] == expected_result
        assert "started_at" in payload
        assert "completed_at" in payload

    @patch("tasks.analytics_tasks._run_async")
    def test_celery_result_to_status_maps_success(self, mock_run_async):
        """celery_result_to_status converts SUCCESS state to 'completed'."""
        mock_run_async.return_value = {"status": "ok"}

        from celery.result import AsyncResult

        from tasks.analytics_tasks import run_dashboard_analysis
        from utils.celery_task_status import celery_result_to_status

        celery_result = run_dashboard_analysis.delay()
        status = celery_result_to_status(AsyncResult(celery_result.id))

        assert status is not None
        assert status["status"] == "completed"
        assert status["progress"] == 100.0
        assert status["result"] == {"status": "ok"}

    @patch("tasks.analytics_tasks._run_async")
    def test_failure_maps_to_failed_status(self, mock_run_async):
        """Task failure maps to 'failed' in celery_result_to_status."""
        mock_run_async.side_effect = RuntimeError("boom")

        from celery.result import AsyncResult

        from celery_app import celery_app
        from tasks.analytics_tasks import run_dashboard_analysis
        from utils.celery_task_status import celery_result_to_status

        celery_app.conf.task_eager_propagates = False
        try:
            celery_result = run_dashboard_analysis.delay()
            status = celery_result_to_status(AsyncResult(celery_result.id))
            assert status is not None
            assert status["status"] == "failed"
            assert status["error"]
        finally:
            celery_app.conf.task_eager_propagates = True


class TestCeleryTaskStatusHelper:
    """Unit tests for celery_result_to_status without running real tasks."""

    def _mock_result(self, state, info=None):
        r = MagicMock()
        r.state = state
        r.info = info or {}
        r.id = "test-id-123"
        return r

    def test_pending_state(self):
        from utils.celery_task_status import celery_result_to_status

        status = celery_result_to_status(self._mock_result("PENDING"))
        assert status["status"] == "pending"
        assert status["progress"] == 0.0

    def test_progress_state(self):
        from utils.celery_task_status import celery_result_to_status

        status = celery_result_to_status(self._mock_result("PROGRESS", {"step": "Scanning", "progress": 42.0}))
        assert status["status"] == "running"
        assert status["progress"] == 42.0
        assert status["current_step"] == "Scanning"

    def test_success_state(self):
        from utils.celery_task_status import celery_result_to_status

        status = celery_result_to_status(
            self._mock_result("SUCCESS", {"result": {"data": 1}, "completed_at": "2026-01-01T00:00:00+00:00"})
        )
        assert status["status"] == "completed"
        assert status["progress"] == 100.0
        assert status["result"] == {"data": 1}

    def test_failure_state(self):
        from utils.celery_task_status import celery_result_to_status

        exc = RuntimeError("bad things happened")
        status = celery_result_to_status(self._mock_result("FAILURE", exc))
        assert status["status"] == "failed"
        assert "bad things" in status["error"]


class TestTaskIdAndDrainScope:
    """#20887: progress goes to the running task's id; a drain waits only for its own run's tasks."""

    def test_back_to_back_tasks_on_one_thread_address_their_own_ids(self):
        from tasks import analytics_tasks

        seen = []

        def fake_update_state(self_, task_id=None, state=None, meta=None):
            seen.append(task_id)

        run = analytics_tasks.run_dashboard_analysis
        with (
            patch("celery.app.task.Task.update_state", fake_update_state),
            patch("tasks.analytics_tasks._run_async", side_effect=lambda coro: (coro.close(), {})[1]),
            patch("tasks.analytics_tasks._wrap", return_value={}),
        ):
            run.apply(task_id="task-one")
            run.apply(task_id="task-two")
        assert seen[:1] == ["task-one"] and "task-two" in seen
        assert all(i == "task-one" for i in seen[: seen.index("task-two")])
        assert analytics_tasks._TASK_ID.get() is None

    @pytest.mark.asyncio
    async def test_drain_waits_only_for_tasks_spawned_by_its_own_run(self):
        import asyncio

        from tasks.analytics_tasks import _drain_after

        release = asyncio.Event()
        foreign = asyncio.ensure_future(release.wait())  # spawned outside any run, never finishes on its own
        spawned = []

        async def work():
            spawned.append(asyncio.ensure_future(asyncio.sleep(0)))
            return "ok"

        try:
            assert await asyncio.wait_for(_drain_after(work()), timeout=5) == "ok"
            assert spawned[0].done() and not foreign.done()
        finally:
            release.set()
            await foreign

    @pytest.mark.asyncio
    async def test_failed_run_settles_its_write_before_retry_adds_its_own(self):
        """#21082: the failed run's snapshot write finishes before the error surfaces; the retry adds exactly one."""
        import asyncio

        from tasks.analytics_tasks import _drain_after

        snapshots = []  # stands in for the ZADD recorder, one entry per run

        def run_that_writes(run_id, fail):
            async def snapshot_write():
                await asyncio.sleep(0.05)
                snapshots.append(run_id)

            async def work():
                asyncio.ensure_future(snapshot_write())
                if fail:
                    raise RuntimeError("boom")
                return "ok"

            return work()

        with pytest.raises(RuntimeError):
            await _drain_after(run_that_writes("first", fail=True))
        assert snapshots == ["first"]  # settled before the failure surfaced
        assert await _drain_after(run_that_writes("retry", fail=False)) == "ok"
        assert snapshots == ["first", "retry"]  # exactly one write per run

    @pytest.mark.asyncio
    async def test_cancelled_run_cancels_only_its_own_tasks(self):
        import asyncio

        from tasks.analytics_tasks import _drain_after

        release = asyncio.Event()
        foreign = asyncio.ensure_future(release.wait())  # different (absent) _OP token
        own = []
        started = asyncio.Event()

        async def work():
            own.append(asyncio.ensure_future(asyncio.sleep(60)))  # the run's mid-write task
            started.set()
            await asyncio.sleep(60)

        runner = asyncio.ensure_future(_drain_after(work()))
        try:
            await started.wait()
            runner.cancel()
            with pytest.raises(asyncio.CancelledError):
                await runner
            assert own[0].cancelled()
            assert not foreign.done()
        finally:
            release.set()
            await foreign

    @pytest.mark.asyncio
    async def test_drain_is_bounded_and_keeps_the_original_error(self, caplog):
        import asyncio

        from tasks import analytics_tasks

        hung = []

        async def work():
            hung.append(asyncio.ensure_future(asyncio.sleep(60)))
            raise RuntimeError("original")

        with patch.object(analytics_tasks, "ANALYTICS_DRAIN_TIMEOUT", 0.05):
            with caplog.at_level("WARNING"):
                with pytest.raises(RuntimeError, match="original"):
                    await asyncio.wait_for(analytics_tasks._drain_after(work()), timeout=5)
        assert hung[0].cancelled()
        msgs = [r.getMessage() for r in caplog.records if "timed out" in r.getMessage()]
        assert any("RuntimeError('original')" in m for m in msgs)

    @pytest.mark.asyncio
    async def test_drain_timeout_on_success_logs_no_error_in_flight(self, caplog):
        import asyncio

        from tasks import analytics_tasks

        hung = []

        async def work():
            hung.append(asyncio.ensure_future(asyncio.sleep(60)))
            return "ok"

        with patch.object(analytics_tasks, "ANALYTICS_DRAIN_TIMEOUT", 0.05):
            with caplog.at_level("WARNING"):
                assert await asyncio.wait_for(analytics_tasks._drain_after(work()), timeout=5) == "ok"
        assert hung[0].cancelled()
        msgs = [r.getMessage() for r in caplog.records if "timed out" in r.getMessage()]
        assert msgs and all("no error in flight" in m and "original error" not in m for m in msgs)
