# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#7469: regression tests for run_or_schedule defensive re-entrancy helper."""

from __future__ import annotations

import asyncio
import gc
import logging
import threading

import pytest

from autobot_shared.async_compat import (
    finish_through_cancel,
    fire_and_forget,
    fire_and_forget_threadsafe,
    pending_background_tasks,
    pending_threadsafe_dispatches,
    run_or_schedule,
)
from autobot_shared.eventually import eventually

# ---------------------------------------------------------------------------
# Sync-entry path: no event loop running
# ---------------------------------------------------------------------------


class TestSyncEntry:
    def test_returns_coro_result_when_no_loop_running(self):
        async def echo(value: int) -> int:
            return value * 2

        assert run_or_schedule(echo(21)) == 42

    def test_propagates_exception_from_coro(self) -> None:
        async def failing() -> None:
            raise ValueError("boom")

        with pytest.raises(ValueError, match="boom"):
            run_or_schedule(failing())

    def test_runs_io_bound_coro(self):
        # Confirm asyncio.run actually drives the loop (sleep would hang
        # if there was no scheduler).
        async def sleep_and_return() -> str:
            await asyncio.sleep(0.001)
            return "ok"

        assert run_or_schedule(sleep_and_return()) == "ok"


# ---------------------------------------------------------------------------
# In-loop path: caller is inside a running event loop
# ---------------------------------------------------------------------------


class TestInLoopEntry:
    @pytest.mark.asyncio
    async def test_returns_coro_result_from_async_context(self):
        # The original re-entrancy crash: asyncio.run(coro) from inside
        # an async function raises RuntimeError. run_or_schedule must
        # detour through a thread pool and succeed.
        async def echo(value: int) -> int:
            return value + 100

        # Calling the SYNC helper from an ASYNC test function exercises
        # the "running loop detected" branch. We can't await it (it's
        # sync) — that's the point of the helper.
        result = run_or_schedule(echo(1))
        assert result == 101

    @pytest.mark.asyncio
    async def test_propagates_exception_through_threadpool(self) -> None:
        async def failing() -> None:
            raise RuntimeError("inner")

        with pytest.raises(RuntimeError, match="inner"):
            run_or_schedule(failing())

    @pytest.mark.asyncio
    async def test_threadpool_path_runs_io_bound_coro(self):
        async def sleep_and_return() -> str:
            await asyncio.sleep(0.001)
            return "from-thread"

        result = run_or_schedule(sleep_and_return())
        assert result == "from-thread"


# ---------------------------------------------------------------------------
# Concurrency: multiple sync entries in parallel threads
# ---------------------------------------------------------------------------


class TestConcurrent:
    def test_independent_calls_in_separate_threads_dont_interfere(self):
        # Each thread has no running loop → each takes the sync-entry
        # path. Confirm they all complete cleanly without sharing state.
        results: list[int] = []
        errors: list[BaseException] = []
        lock = threading.Lock()

        async def compute(i: int) -> int:
            await asyncio.sleep(0.001)
            return i * i

        def worker(i: int) -> None:
            try:
                value = run_or_schedule(compute(i))
                with lock:
                    results.append(value)
            except BaseException as e:
                with lock:
                    errors.append(e)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == []
        assert sorted(results) == [0, 1, 4, 9, 16, 25, 36, 49]


# ---------------------------------------------------------------------------
# #15522: fire_and_forget must keep the task alive and surface its failures
# ---------------------------------------------------------------------------


class TestFireAndForget:
    async def test_the_task_is_retained_while_pending_and_released_when_done(self) -> None:
        release = asyncio.Event()

        async def waits() -> str:
            await release.wait()
            return "done"

        task = fire_and_forget(waits(), name="probe-retained")
        assert task in pending_background_tasks(), "the task was not retained while pending"

        release.set()
        assert await task == "done"
        await asyncio.sleep(0)
        assert task not in pending_background_tasks(), "the done callback never released the reference"

    async def test_the_task_survives_the_caller_dropping_its_reference(self) -> None:
        """The live #15522 failure: a discarded task is collectable before it runs.

        The caller keeps NO reference here and a collection is forced before the
        loop gets a chance to run the coroutine, which is exactly the shape that
        made one self-update firing execute and the next produce nothing at all.
        """
        ran: list[str] = []

        async def records() -> None:
            ran.append("executed")

        fire_and_forget(records(), name="probe-collectable")
        gc.collect()
        # Wait on the outcome, not a fixed window a busy runner can miss (#16255)
        await eventually(lambda: ran == ["executed"])
        assert ran == ["executed"], "the task was collected before it executed"

    async def test_a_launch_failure_is_logged_rather_than_swallowed(self, caplog) -> None:
        """Nothing awaits these tasks, so the callback is the only place a raise can surface."""

        async def explodes() -> None:
            raise RuntimeError("ansible launch failed")

        with caplog.at_level(logging.ERROR):
            task = fire_and_forget(explodes(), name="probe-failing")
            with pytest.raises(RuntimeError):
                await task
            await asyncio.sleep(0)

        logged = "\n".join(record.getMessage() for record in caplog.records)
        assert "probe-failing" in logged, f"the failing task was not named in any log record: {logged!r}"
        assert "ansible launch failed" in logged, f"the exception was swallowed: {logged!r}"
        assert task not in pending_background_tasks()


# ---------------------------------------------------------------------------
# #15636: the hand-off a thread that is not running the loop has to use
# ---------------------------------------------------------------------------


class TestFireAndForgetThreadsafe:
    async def test_a_coroutine_handed_over_from_another_thread_actually_runs(self) -> None:
        """``fire_and_forget`` raises here; this is what a foreign thread needs.

        ``asyncio.create_task`` requires a loop running in the CALLING thread.
        A watchdog Observer callback has none, so every launch it made raised
        ``RuntimeError`` and the coroutine never ran at all (#15636).
        """
        loop = asyncio.get_running_loop()
        ran: list[str] = []
        raised: list[BaseException] = []

        async def records() -> None:
            ran.append("executed")

        def from_a_foreign_thread() -> None:
            try:
                fire_and_forget_threadsafe(records(), name="probe-crossthread", loop=loop)
            except BaseException as exc:  # noqa: BLE001 - the raise is the finding
                raised.append(exc)

        worker = threading.Thread(target=from_a_foreign_thread)
        worker.start()
        worker.join(timeout=5)

        assert raised == [], f"the hand-off raised on the foreign thread: {raised!r}"
        # Wait on the outcome, not a hand-rolled poll loop (#16255)
        await eventually(lambda: ran == ["executed"])
        assert ran == ["executed"], "the coroutine handed over from another thread never ran"

    async def test_the_future_is_retained_while_pending_and_released_when_done(self) -> None:
        release = asyncio.Event()
        loop = asyncio.get_running_loop()

        async def waits() -> str:
            await release.wait()
            return "done"

        future = fire_and_forget_threadsafe(waits(), name="probe-crossthread-retained", loop=loop)
        assert future is not None
        assert future in pending_threadsafe_dispatches(), "the future was not retained while pending"

        release.set()
        await eventually(future.done)  # wait on the outcome, not a hand-rolled poll loop (#16255)
        assert future.result(timeout=5) == "done"
        assert future not in pending_threadsafe_dispatches(), "the done callback never released the reference"

    async def test_a_failure_is_reported_rather_than_swallowed(self, caplog) -> None:
        loop = asyncio.get_running_loop()

        async def explodes() -> None:
            raise RuntimeError("cross-thread write failed")

        with caplog.at_level(logging.ERROR):
            future = fire_and_forget_threadsafe(explodes(), name="probe-crossthread-failing", loop=loop)
            assert future is not None
            for _ in range(200):
                await asyncio.sleep(0.01)
                if future.done():
                    break

        logged = "\n".join(record.getMessage() for record in caplog.records)
        assert "probe-crossthread-failing" in logged, f"the failing launch was not named: {logged!r}"
        assert "cross-thread write failed" in logged, f"the exception was swallowed: {logged!r}"

    def test_no_captured_loop_returns_none_so_the_caller_can_tell(self, caplog) -> None:
        """A falsy return is how a handler knows not to record the work as done."""
        ran: list[str] = []

        async def records() -> None:
            ran.append("executed")

        with caplog.at_level(logging.ERROR):
            assert fire_and_forget_threadsafe(records(), name="probe-no-loop", loop=None) is None

        assert ran == []
        assert "probe-no-loop" in "\n".join(record.getMessage() for record in caplog.records)


def test_a_threadsafe_dispatch_whose_loop_closed_is_pruned():
    """#23031: a loop closed before it ran the hand-over must not leave the future retained forever."""
    loop = asyncio.new_event_loop()
    coro = asyncio.sleep(0)
    future = fire_and_forget_threadsafe(coro, name="closed-loop", loop=loop)
    assert future in pending_threadsafe_dispatches()
    loop.close()
    assert future not in pending_threadsafe_dispatches()
    assert future.cancelled()
    coro.close()


# ---------------------------------------------------------------------------
# finish_through_cancel (#23782)
# ---------------------------------------------------------------------------


def _gated_work(fail: bool = False):
    """A caller running work that waits for ``release``, started and parked."""
    release, finished = asyncio.Event(), []

    async def work() -> str:
        await release.wait()
        finished.append(True)
        if fail:
            raise OSError("secret detail")
        return "done"

    caller = asyncio.create_task(finish_through_cancel(work(), name="probe-work"))
    return caller, release, finished


async def _turns() -> None:
    """Give the loop enough turns to deliver a cancel to a parked task."""
    for _ in range(3):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_the_result_is_returned_when_nobody_cancels():
    caller, release, _ = _gated_work()
    release.set()
    assert await caller == "done"


@pytest.mark.asyncio
@pytest.mark.parametrize("cancels", [1, 2])
async def test_a_cancelled_caller_waits_for_the_work_to_finish(cancels):
    caller, release, finished = _gated_work()
    await _turns()
    for _ in range(cancels):
        caller.cancel()
        await _turns()
    assert not caller.done(), "the caller left while the work was still running"
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await caller
    assert finished == [True]


@pytest.mark.asyncio
async def test_a_failure_without_a_cancel_is_raised():
    caller, release, _ = _gated_work(fail=True)
    release.set()
    with pytest.raises(OSError):
        await caller


@pytest.mark.asyncio
async def test_a_failure_after_a_cancel_is_logged_and_the_cancel_is_raised(caplog):
    caller, release, _ = _gated_work(fail=True)
    await _turns()
    caller.cancel()
    await _turns()
    with caplog.at_level(logging.ERROR):
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await caller
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert "probe-work" in logged and "OSError" in logged
    assert "secret detail" not in logged


@pytest.mark.asyncio
async def test_work_that_is_itself_cancelled_ends_the_wait():
    work = asyncio.get_running_loop().create_future()
    caller = asyncio.create_task(finish_through_cancel(work, name="probe-cancelled-work"))
    await _turns()
    work.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    assert caller.cancelling() == 0, "nobody cancelled the caller"


@pytest.mark.asyncio
async def test_a_cancel_in_the_same_tick_as_completion_is_not_lost():
    work = asyncio.get_running_loop().create_future()
    caller = asyncio.create_task(finish_through_cancel(work, name="probe-same-tick"))
    await _turns()
    work.set_result("done")
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller


@pytest.mark.asyncio
async def test_repeated_cancels_are_logged_once(caplog):
    caller, release, _ = _gated_work()
    await _turns()
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            caller.cancel()
            await _turns()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await caller
    assert [r.getMessage() for r in caplog.records if "probe-work" in r.getMessage()] == [
        "probe-work: cancelled while still running; waiting for it to finish"
    ]
