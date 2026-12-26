# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``SingleFlight``: one shared task per key (#22597)."""

import asyncio
import contextvars
import gc
import weakref

import pytest

from autobot_shared.single_flight import SingleFlight


class _Build:
    """A factory that blocks until released and counts its starts."""

    def __init__(self, error: Exception | None = None) -> None:
        self.starts = 0
        self.gate = asyncio.Event()
        self.error = error

    async def __call__(self) -> int:
        self.starts += 1
        mine = self.starts
        await self.gate.wait()
        if self.error:
            raise self.error
        return mine


async def _start(*coros):
    """Schedule the callers and let them (and the task they start) reach the gate."""
    callers = [asyncio.ensure_future(c) for c in coros]
    for _ in range(3):
        await asyncio.sleep(0)
    return callers


@pytest.mark.asyncio
async def test_callers_of_one_key_share_one_task_and_keys_are_independent() -> None:
    flight, build = SingleFlight(), _Build()
    callers = await _start(flight.run("a", build), flight.run("a", build), flight.run("b", build))
    build.gate.set()
    first, second, other = await asyncio.gather(*callers)
    assert build.starts == 2 and first == second != other


@pytest.mark.asyncio
async def test_a_cancelled_caller_does_not_cancel_the_task() -> None:
    flight, build = SingleFlight(), _Build()
    leader, follower = await _start(flight.run("a", build), flight.run("a", build))
    leader.cancel()
    await asyncio.sleep(0)
    build.gate.set()
    assert await follower == 1 and leader.cancelled()


@pytest.mark.asyncio
async def test_a_finished_task_leaves_its_slot_and_is_not_kept_alive() -> None:
    flight, build = SingleFlight(), _Build()
    build.gate.set()
    caller = asyncio.ensure_future(flight.run("a", build))
    await asyncio.sleep(0)
    finished = weakref.ref(flight.current("a"))
    await caller
    await asyncio.sleep(0)
    gc.collect()
    assert flight.current("a") is None and finished() is None
    assert await flight.run("a", build) == 2


@pytest.mark.asyncio
async def test_a_failure_reaches_every_waiter_and_the_next_call_retries() -> None:
    flight, build = SingleFlight(), _Build(error=ValueError("boom"))
    callers = await _start(flight.run("a", build), flight.run("a", build))
    build.gate.set()
    outcomes = await asyncio.gather(*callers, return_exceptions=True)
    assert [type(o) for o in outcomes] == [ValueError, ValueError] and build.starts == 1
    build.error = None
    assert await flight.run("a", build) == 2


@pytest.mark.asyncio
async def test_a_failure_nobody_waits_for_is_still_retrieved() -> None:
    loop = asyncio.get_running_loop()
    reported: list[dict] = []
    previous = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: reported.append(context))
    try:
        flight, build = SingleFlight(), _Build(error=ValueError("boom"))
        (only,) = await _start(flight.run("a", build))
        only.cancel()
        await asyncio.sleep(0)
        build.gate.set()
        for _ in range(3):
            await asyncio.sleep(0)
        del only
        gc.collect()
    finally:
        loop.set_exception_handler(previous)
    assert reported == []


@pytest.mark.asyncio
async def test_forget_starts_fresh_and_the_old_task_does_not_clear_the_new_slot() -> None:
    flight, old, new = SingleFlight(), _Build(), _Build()
    (before,) = await _start(flight.run("a", old))
    flight.forget("a")
    (after,) = await _start(flight.run("a", new))
    newer = flight.current("a")
    old.gate.set()
    assert await before == 1
    await asyncio.sleep(0)
    assert flight.current("a") is newer
    new.gate.set()
    assert await after == 1 and new.starts == 1


@pytest.mark.parametrize("close_first_loop", [True, False])
def test_a_task_left_by_another_loop_is_replaced(close_first_loop: bool) -> None:
    flight: SingleFlight = SingleFlight()
    first = asyncio.new_event_loop()
    second = asyncio.new_event_loop()

    async def _never() -> int:
        await asyncio.Event().wait()
        return 0

    async def _leave_behind() -> None:
        caller = asyncio.ensure_future(flight.run("a", _never))
        await asyncio.sleep(0)
        caller.cancel()

    async def _one() -> int:
        return 1

    try:
        first.run_until_complete(_leave_behind())
        leftover = flight.current("a")
        if close_first_loop:
            first.close()
        assert second.run_until_complete(flight.run("a", _one)) == 1
    finally:
        if not first.is_closed():
            leftover.cancel()
            first.run_until_complete(asyncio.gather(leftover, return_exceptions=True))
            first.close()
        second.close()


@pytest.mark.asyncio
async def test_the_task_runs_in_the_first_callers_context() -> None:
    who: contextvars.ContextVar[str] = contextvars.ContextVar("who")
    flight, gate = SingleFlight(), asyncio.Event()

    async def _read() -> str:
        await gate.wait()
        return who.get()

    async def _call(name: str) -> str:
        who.set(name)
        return await flight.run("a", _read)

    callers = await _start(_call("first"), _call("second"))
    gate.set()
    assert await asyncio.gather(*callers) == ["first", "first"]


@pytest.mark.asyncio
async def test_a_forgotten_task_with_no_waiter_is_not_collected_mid_run() -> None:
    flight: SingleFlight = SingleFlight()

    async def _orphan() -> None:
        await asyncio.get_running_loop().create_future()  # referenced only by this task: collectable if we are not

    (caller,) = await _start(flight.run("a", _orphan))
    held = weakref.ref(flight.current("a"))
    flight.forget("a")
    caller.cancel()
    await asyncio.sleep(0)
    del caller
    gc.collect()
    task = held()
    assert task is not None and not task.done()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("abandoned", [True, False])
@pytest.mark.asyncio
async def test_a_failure_is_logged_by_type_only_when_nobody_waits(abandoned: bool, caplog) -> None:
    flight, build = SingleFlight(), _Build(error=ValueError("secret-text"))
    (caller,) = await _start(flight.run("a", build))
    if abandoned:
        caller.cancel()
        await asyncio.sleep(0)
    build.gate.set()
    await asyncio.gather(caller, return_exceptions=True)
    for _ in range(3):
        await asyncio.sleep(0)
    logged = [r.getMessage() for r in caplog.records if r.name == "autobot_shared.single_flight"]
    assert len(logged) == (1 if abandoned else 0)
    assert all("ValueError" in line and "secret-text" not in line for line in logged)


@pytest.mark.asyncio
async def test_a_timed_wait_reports_and_leaves_the_task_running() -> None:
    flight, build = SingleFlight(), _Build()
    task = flight.start("a", build)
    assert await flight.wait(task, timeout=0.01) is False
    assert flight.start("a", build) is task and flight.live("a") is task
    build.gate.set()
    assert await flight.wait(task) is True and task.result() == 1
