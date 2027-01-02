# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The single-flight guard has to cover every caller, and outlast the orphan (#13602).

#12779 added a lock and a cancel token so an abandoned duplicate scan could not
accumulate. Two holes remained, and both let the accumulation back in:

1. `/report` submitted its own scan straight to the shared analytics executor
   with neither the lock nor the token. Same executor, same 8 workers — so a
   report queued a full walk regardless of one already running, and its orphan
   could not be told to stop.

2. The lock was released in a `finally` that ran on timeout, while the orphan
   thread was still going. The next poll therefore acquired it immediately and
   queued a second full scan on top of the first.

Both are invisible from outside: the endpoint returns, the log says the scan
timed out, and nothing reports that the work is still running or that scans are
stacking.
"""

from __future__ import annotations

import asyncio
import sys
import threading

import pytest

import api.codebase_analytics.endpoints.duplicates as dup_mod
import api.codebase_analytics.endpoints.report as report_mod
from api.codebase_analytics import background_work
from api.codebase_analytics.endpoints.scan_responses import response_for
from initialization import lifespan_shutdown
from initialization.lifespan import _ShutdownReport


@pytest.fixture(autouse=True)
async def _single_flight_lock_is_free():
    """Keep the loop pumping until the module-global lock is free.

    The lock is released only by a done-callback on the executor future. That
    callback is delivered with `loop.call_soon_threadsafe` onto the TEST's own
    event loop — and pytest-asyncio closes that loop at teardown.
    `_call_set_state` checks `dest_loop.is_closed()` and returns silently, so
    once the loop is gone the callback NEVER fires and the lock is leaked
    permanently, not late.

    That is why this fixture is `async` and function-scoped, and why the poll is
    `await asyncio.sleep(...)`: its post-yield body runs inside the still-open
    loop, which is what lets the pending callback be delivered at all. Replace
    the await with `time.sleep` and it waits the full budget and then fails
    forever; set `asyncio_default_fixture_loop_scope` to `session` and this
    stops working silently.

    Without it, the next test called `_run_standard_analysis` while the lock was
    still held, took the "already in flight" decline, and returned None — so
    `task.cancel()` landed on a finished task and
    `test_an_outer_cancel_still_signals_the_orphan` failed with "DID NOT RAISE
    CancelledError" on a loaded runner.

    Do NOT swap the lock per test with monkeypatch (as the #12779 tests do —
    safe there, they never submit to the executor). The release is
    `lambda _f: _duplicate_scan_lock.release()`, which resolves the module
    global at CALLBACK time: a late callback firing after monkeypatch restores
    would release a lock this test never took.
    """
    await _wait_for_lock()
    yield
    await _wait_for_lock()


_LOCK_POLL_SECONDS = 0.05


async def _wait_for_lock(timeout: float = 10.0) -> None:
    """Budget assumes stubbed detectors: it bounds orphan-exit plus one loop
    iteration, not real scan work. Measured need is ~52ms."""
    for _ in range(int(timeout / _LOCK_POLL_SECONDS)):
        if dup_mod._duplicate_scan_lock.acquire(blocking=False):
            dup_mod._duplicate_scan_lock.release()
            return
        await asyncio.sleep(_LOCK_POLL_SECONDS)
    raise AssertionError(
        f"_duplicate_scan_lock still held {timeout:.0f}s after the test finished — either a "
        "test abandoned a scan without waiting for the release, or _run_standard_analysis "
        "failed to release it"
    )


class TestReportUsesTheGuardedScan:
    @pytest.mark.asyncio
    async def test_report_does_not_queue_a_scan_while_one_is_in_flight(self, monkeypatch, tmp_path):
        """With the lock held, /report's duplicate analysis must decline rather
        than start a second walk on the shared executor."""
        submitted: list[str] = []

        def _record(*_args, **_kwargs):
            submitted.append("scan")
            raise AssertionError("a second scan was queued while one was in flight")

        monkeypatch.setattr(dup_mod, "DuplicateCodeDetector", _record)

        assert dup_mod._duplicate_scan_lock.acquire(blocking=False)
        try:
            result = await report_mod._get_duplicate_analysis(project_root=tmp_path)
        finally:
            dup_mod._duplicate_scan_lock.release()

        assert result is None, "an in-flight scan yields no result rather than a duplicate scan"
        assert submitted == [], "the report path must go through the single-flight guard"

    @pytest.mark.asyncio
    async def test_report_returns_the_guarded_scans_result(self, monkeypatch, tmp_path):
        """Delegation must not silently drop a successful analysis.

        The stub carries the counters the success log reads: a bare object made
        this fail through the handler's `except Exception`, which is worth
        noting — a delegation that returned something unexpected would be
        reported as "duplicate analysis failed", not as a wiring bug.
        """

        class _Analysis:
            total_duplicates = 3
            high_similarity_count = 1
            medium_similarity_count = 1
            low_similarity_count = 1

        sentinel = _Analysis()

        async def _fake(project_root, min_similarity):
            return sentinel

        monkeypatch.setattr(report_mod, "_run_standard_analysis", _fake)

        assert await report_mod._get_duplicate_analysis(project_root=tmp_path) is sentinel


class TestTheLockOutlastsTheOrphan:
    @pytest.mark.asyncio
    async def test_lock_stays_held_until_the_abandoned_scan_exits(self, monkeypatch, tmp_path):
        """On timeout the thread survives. Releasing the lock then is what let
        abandoned scans stack — the very accumulation #12779 set out to stop."""
        release_thread = threading.Event()
        started = threading.Event()

        class _SlowDetector:
            def __init__(self, **kwargs):
                self._cancel_token = kwargs.get("cancel_token")

            def run_analysis(self):
                started.set()
                release_thread.wait(timeout=30)
                return "done"

        monkeypatch.setattr(dup_mod, "DuplicateCodeDetector", _SlowDetector)
        monkeypatch.setattr(dup_mod.AnalyticsConfig, "DUPLICATE_DETECTION_TIMEOUT", 0.1)

        with pytest.raises(dup_mod.ScanTimedOut):
            await dup_mod._run_standard_analysis(str(tmp_path), 0.5)
        assert started.is_set()

        # The orphan is still running: the guard must still be closed.
        acquired = dup_mod._duplicate_scan_lock.acquire(blocking=False)
        if acquired:
            dup_mod._duplicate_scan_lock.release()
        assert not acquired, "the lock was released while the abandoned scan was still running"

        # Once it exits, the guard reopens — otherwise this is a permanent block,
        # which would be a worse bug than the one being fixed.
        release_thread.set()
        for _ in range(100):
            if dup_mod._duplicate_scan_lock.acquire(blocking=False):
                dup_mod._duplicate_scan_lock.release()
                break
            await asyncio.sleep(0.05)
        else:
            pytest.fail("the lock was never released after the abandoned scan finished")

    @pytest.mark.asyncio
    async def test_the_abandoned_scan_is_told_to_stop(self, monkeypatch, tmp_path):
        """Holding the lock is only bounded because the thread can be cancelled."""
        seen_token: dict[str, threading.Event | None] = {}
        proceed = threading.Event()

        class _SlowDetector:
            def __init__(self, **kwargs):
                seen_token["token"] = kwargs.get("cancel_token")

            def run_analysis(self):
                proceed.wait(timeout=30)
                return "done"

        monkeypatch.setattr(dup_mod, "DuplicateCodeDetector", _SlowDetector)
        monkeypatch.setattr(dup_mod.AnalyticsConfig, "DUPLICATE_DETECTION_TIMEOUT", 0.1)

        with pytest.raises(dup_mod.ScanTimedOut):
            await dup_mod._run_standard_analysis(str(tmp_path), 0.5)
        token = seen_token["token"]
        assert token is not None, "the scan must be given a cancel token"
        assert token.is_set(), "an abandoned scan must be signalled to stop"
        proceed.set()


class TestCancellationIsNotATimeout:
    """#14014 review: `CancelledError` is not `TimeoutError`, so it skipped the
    timeout handler entirely and fell through to `finally`.

    The lock was released with the token never set — and because the future is
    shielded, the orphan kept burning an executor thread with no way to stop it.
    That is the accumulation both #12779 and this work exist to close, reachable
    via uvicorn graceful shutdown and via any outer deadline tighter than the
    inner one. `/report` now wraps this call in its own deadline, so the two are
    nested and the margin between them is the only thing that was preventing it.
    """

    @pytest.mark.asyncio
    async def test_an_outer_cancel_still_signals_the_orphan(self, monkeypatch, tmp_path):
        seen: dict[str, threading.Event | None] = {}
        proceed = threading.Event()
        started = threading.Event()

        class _SlowDetector:
            def __init__(self, **kwargs):
                seen["token"] = kwargs.get("cancel_token")

            def run_analysis(self):
                started.set()
                proceed.wait(timeout=30)
                return "done"

        monkeypatch.setattr(dup_mod, "DuplicateCodeDetector", _SlowDetector)

        task = asyncio.ensure_future(dup_mod._run_standard_analysis(str(tmp_path), 0.5))
        await asyncio.get_running_loop().run_in_executor(None, started.wait, 10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert seen["token"] is not None
        assert seen["token"].is_set(), "a cancelled scan must be signalled to stop, exactly like a timed-out one"

        # And the guard must stay shut until the orphan actually exits.
        acquired = dup_mod._duplicate_scan_lock.acquire(blocking=False)
        if acquired:
            dup_mod._duplicate_scan_lock.release()
        assert not acquired, "the lock was released while the cancelled scan was still running"

        proceed.set()
        for _ in range(100):
            if dup_mod._duplicate_scan_lock.acquire(blocking=False):
                dup_mod._duplicate_scan_lock.release()
                break
            await asyncio.sleep(0.05)
        else:
            pytest.fail("the lock was never released after the cancelled scan finished")


class _WaitsForItsToken:
    """A scan that runs until its cancel token is set, like the real detector's loops."""

    tokens: list[threading.Event] = []
    started: threading.Event

    def __init__(self, **kwargs):
        self._cancel_token = kwargs["cancel_token"]
        self.tokens.append(self._cancel_token)

    def run_analysis(self):
        self.started.set()
        self._cancel_token.wait(timeout=10)
        return "part of a result"


class _FinishesAtOnce(_WaitsForItsToken):
    def run_analysis(self):
        return "whole result"


class _Report:
    """Runs a shutdown step the way ``_ShutdownReport.run`` does, without hiding its failure."""

    def __init__(self):
        self.labels: list[str] = []

    async def run(self, label, step):
        await step
        self.labels.append(label)
        return True


class TestServerShutdownStopsTheScan:
    @pytest.fixture(autouse=True)
    def _fresh_scan_records(self, monkeypatch):
        monkeypatch.setattr(_WaitsForItsToken, "tokens", [])
        monkeypatch.setattr(_WaitsForItsToken, "started", threading.Event(), raising=False)

    @pytest.mark.asyncio
    async def test_the_shutdown_step_stops_a_running_scan(self, monkeypatch, tmp_path):
        monkeypatch.setattr(dup_mod, "DuplicateCodeDetector", _WaitsForItsToken)
        task = asyncio.ensure_future(dup_mod._run_standard_analysis(str(tmp_path), 0.5))
        assert await asyncio.to_thread(_WaitsForItsToken.started.wait, 10)

        report = _Report()
        await lifespan_shutdown.drain_source_delete_cleanups(report)

        assert report.labels == ["Codebase analytics background work stop"]
        assert _WaitsForItsToken.tokens[0].is_set()
        # A stopped scan's partial return is never handed on as a result.
        with pytest.raises(dup_mod.ScanStopped) as stopped:
            await asyncio.wait_for(task, timeout=5)
        assert response_for(stopped.value)["storage_type"] == "stopped"

    @pytest.mark.asyncio
    async def test_the_source_cleanups_are_awaited_when_the_scan_stop_fails(self, monkeypatch):
        drained = []

        def _fail():
            raise RuntimeError("no token")

        async def _drain():
            drained.append(True)

        monkeypatch.setattr(background_work, "stop_duplicate_scan", _fail)
        monkeypatch.setattr(background_work, "drain_source_cleanups", _drain)

        with pytest.raises(RuntimeError):
            await background_work.stop_background_work()
        assert drained == [True]

    @pytest.mark.asyncio
    async def test_a_failed_import_is_reported_and_the_shutdown_goes_on(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "api.codebase_analytics.background_work", None)
        report = _ShutdownReport()

        await lifespan_shutdown.drain_source_delete_cleanups(report)

        assert report.failed_steps == ["Codebase analytics background work stop"]

    @pytest.mark.asyncio
    async def test_the_scan_that_just_took_the_lock_is_the_one_told_to_stop(self):
        """A scan is stoppable from the moment it holds the lock, before its work is submitted."""
        finished, running = threading.Event(), threading.Event()
        dup_mod._take_scan_lock(finished).release()
        lock = dup_mod._take_scan_lock(running)
        try:
            dup_mod.stop_duplicate_scan()
        finally:
            lock.release()

        assert running.is_set()
        assert not finished.is_set()

    @pytest.mark.asyncio
    async def test_the_token_of_a_finished_scan_is_left_alone(self, monkeypatch, tmp_path):
        monkeypatch.setattr(dup_mod, "DuplicateCodeDetector", _FinishesAtOnce)
        assert await dup_mod._run_standard_analysis(str(tmp_path), 0.5) == "whole result"

        dup_mod.stop_duplicate_scan()

        assert not _FinishesAtOnce.tokens[0].is_set()
        assert await dup_mod._run_standard_analysis(str(tmp_path), 0.5) == "whole result"
        assert _FinishesAtOnce.tokens[1] is not _FinishesAtOnce.tokens[0]
