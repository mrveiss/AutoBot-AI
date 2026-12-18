# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Observer delivery survives cancellation and an attempt ends in ONE terminal event (#23031, #21929).

Notification is awaited inline. A cancellation that lands while a delivery is awaiting must not tear it
half-way, must not leave a started attempt without a terminal event, and must not add a second terminal
event after one has begun. Each test parks an observer on an ``asyncio.Event``, cancels the caller, then
releases it, so the interleaving is deterministic.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from autobot_shared.monotonic_clock import FakeClock
from testkit.provider_call_doubles import CLOCK_START_S, NoRetry, OpenGate, PassthroughBreaker, TimedProvider

from . import base_provider, notify_delivery
from .admission import AdmissionTimeout
from .base_provider import BaseProvider
from .models import LLMRequest


class _ParkingRegistry:
    """Stand-in for the observer registry: records each delivery and parks one kind until released."""

    def __init__(self, park: str | None) -> None:
        self.events: list[str] = []
        self._park = park
        self.parked = asyncio.Event()
        self.release = asyncio.Event()

    async def _deliver(self, kind: str) -> None:
        self.events.append(kind)  # the observer ran
        if kind == self._park:
            self.parked.set()
            await self.release.wait()

    async def notify_request(self, *_args) -> None:
        await self._deliver("start")

    async def notify_response(self, *_args) -> None:
        await self._deliver("response")

    async def notify_error(self, *_args) -> None:
        await self._deliver("error")


def _wire(monkeypatch, park: str | None) -> tuple[_ParkingRegistry, TimedProvider]:
    clock = FakeClock(CLOCK_START_S)
    registry = _ParkingRegistry(park)

    @asynccontextmanager
    async def _token(_key):
        yield

    monkeypatch.setattr(base_provider, "time", SimpleNamespace(monotonic=clock))
    monkeypatch.setattr(base_provider, "get_llm_rate_limiter", lambda: SimpleNamespace(acquire=_token))
    monkeypatch.setattr(base_provider, "get_backoff_handler", lambda: NoRetry())
    monkeypatch.setattr(base_provider, "get_token_budget_gate", lambda: OpenGate())
    monkeypatch.setattr(BaseProvider, "_completion_circuit_breaker", lambda self: PassthroughBreaker())
    monkeypatch.setattr(base_provider, "obs_registry", registry)
    return registry, TimedProvider(clock)


def _request() -> LLMRequest:
    return LLMRequest(messages=[{"role": "user", "content": "hi"}])


async def _cancel_while_parked(registry: _ParkingRegistry, provider: TimedProvider) -> None:
    call = asyncio.create_task(provider.chat_completion(_request()))
    await registry.parked.wait()
    call.cancel()
    registry.release.set()
    with pytest.raises(asyncio.CancelledError):
        await call


async def test_cancel_during_start_notify_delivers_start_then_one_error(monkeypatch):
    registry, provider = _wire(monkeypatch, park="start")

    await _cancel_while_parked(registry, provider)

    assert registry.events == ["start", "error"]


async def test_cancel_during_response_notify_sends_no_second_terminal(monkeypatch):
    registry, provider = _wire(monkeypatch, park="response")

    await _cancel_while_parked(registry, provider)

    assert registry.events == ["start", "response"]


async def test_uncancelled_success_is_start_then_response(monkeypatch):
    registry, provider = _wire(monkeypatch, park=None)

    response = await provider.chat_completion(_request())

    assert response.content == "ok"
    assert registry.events == ["start", "response"]


async def test_uncancelled_failure_is_start_then_error(monkeypatch):
    registry, provider = _wire(monkeypatch, park=None)

    async def _raise(_request):
        raise RuntimeError("boom")

    monkeypatch.setattr(provider, "_guarded_completion", _raise)

    with pytest.raises(RuntimeError, match="boom"):
        await provider.chat_completion(_request())

    assert registry.events == ["start", "error"]


@pytest.fixture(autouse=True)
async def _drain_unwatched_deliveries():
    """A failed test must not leak unwatched deliveries into the next one."""
    yield
    pending = notify_delivery.pending_unwatched()
    for task in pending:
        task.cancel()
    await asyncio.gather(*pending, return_exceptions=True)
    notify_delivery._UNWATCHED_DELIVERIES.clear()


async def _until(predicate) -> None:
    """Yield to the loop until *predicate* holds (no timed sleep; bounded only so a failure cannot hang)."""

    async def _spin() -> None:
        while not predicate():
            await asyncio.sleep(0)

    await asyncio.wait_for(_spin(), 5)


async def test_a_stuck_observer_does_not_hang_a_cancelled_caller(monkeypatch):
    registry, provider = _wire(monkeypatch, park="start")
    monkeypatch.setattr(notify_delivery, "NOTIFY_CANCEL_GRACE_S", 0.01)
    call = asyncio.create_task(provider.chat_completion(_request()))
    await registry.parked.wait()
    call.cancel()  # the observer is not released until the grace has lapsed

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(call, 5)

    # the caller moved on; its one terminal is queued BEHIND the stalled start, never ahead of it
    assert registry.events == ["start"]
    assert len(notify_delivery.pending_unwatched()) == 2
    registry.release.set()  # now let the parked observer finish and drain the unwatched deliveries
    await asyncio.gather(*notify_delivery._UNWATCHED_DELIVERIES)
    assert not notify_delivery._UNWATCHED_DELIVERIES
    assert registry.events == ["start", "error"]


async def test_cancel_while_queued_in_the_admission_gate_sends_one_error(monkeypatch):
    registry, provider = _wire(monkeypatch, park=None)
    await provider._admission.acquire()  # another call holds the only slot
    call = asyncio.create_task(provider.chat_completion(_request()))
    await _until(lambda: provider._admission.waiting == 1)

    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    provider._admission.release()

    assert registry.events == ["start", "error"]


async def test_cancel_during_the_provider_call_sends_start_then_one_error(monkeypatch):
    registry, provider = _wire(monkeypatch, park=None)
    inside, never = asyncio.Event(), asyncio.Event()

    async def _parked_call(_request):
        inside.set()
        await never.wait()

    monkeypatch.setattr(provider, "_guarded_completion", _parked_call)
    call = asyncio.create_task(provider.chat_completion(_request()))
    await inside.wait()

    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call

    assert registry.events == ["start", "error"]


async def test_cancel_during_the_error_notify_sends_one_error_and_propagates(monkeypatch):
    registry, provider = _wire(monkeypatch, park="error")

    async def _raise(_request):
        raise RuntimeError("boom")

    monkeypatch.setattr(provider, "_guarded_completion", _raise)
    call = asyncio.create_task(provider.chat_completion(_request()))
    await registry.parked.wait()  # parked inside the error delivery

    await _cancel_while_parked_call(registry, call)

    assert registry.events == ["start", "error"]


async def _cancel_while_parked_call(registry: _ParkingRegistry, call: asyncio.Task) -> None:
    call.cancel()
    registry.release.set()
    with pytest.raises(asyncio.CancelledError):
        await call


async def test_double_cancel_during_the_grace_wait_propagates_with_one_terminal(monkeypatch):
    registry, provider = _wire(monkeypatch, park="start")
    in_grace = asyncio.Event()
    real_grace = notify_delivery._await_grace

    async def _signalling_grace(task, timeout):
        in_grace.set()
        await real_grace(task, timeout)

    monkeypatch.setattr(notify_delivery, "_await_grace", _signalling_grace)
    call = asyncio.create_task(provider.chat_completion(_request()))
    await registry.parked.wait()
    call.cancel()
    await in_grace.wait()  # the caller is now waiting out the grace behind the parked observer

    call.cancel()  # second cancel, mid-grace
    registry.release.set()  # the start finishes, so the queued terminal can follow at once
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(call, 5)

    await asyncio.gather(*notify_delivery._UNWATCHED_DELIVERIES)
    assert registry.events == ["start", "error"]
    await asyncio.gather(*notify_delivery._UNWATCHED_DELIVERIES)
    assert registry.events == ["start", "error"]


async def test_admission_timeout_is_start_then_response_and_no_error(monkeypatch):
    registry, provider = _wire(monkeypatch, park=None)

    @asynccontextmanager
    async def _timed_out(_priority):
        raise AdmissionTimeout("no slot")
        yield  # pragma: no cover

    monkeypatch.setattr(provider._admission, "slot", _timed_out)

    response = await provider.chat_completion(_request())

    assert response.error.startswith("admission timeout")
    assert registry.events == ["start", "response"]


async def test_a_caller_cancel_racing_an_observer_self_cancel_still_propagates():
    park = asyncio.Event()

    async def _observer() -> None:
        await park.wait()
        raise asyncio.CancelledError  # the observer cancels ITSELF

    caller = asyncio.create_task(notify_delivery.deliver(_observer()))
    await asyncio.sleep(0)  # the delivery is parked
    park.set()  # the observer's self-cancel is now scheduled ahead of the caller's wake-up...
    caller.cancel()  # ...and the caller is cancelled in the same step

    assert await caller is True  # the caller cancel was not swallowed


async def test_an_observer_self_cancel_alone_does_not_cancel_the_caller():
    async def _observer() -> None:
        raise asyncio.CancelledError

    assert await notify_delivery.deliver(_observer()) is False


async def test_the_terminal_never_runs_before_a_stalled_start_finishes(monkeypatch):
    registry, provider = _wire(monkeypatch, park="start")
    monkeypatch.setattr(notify_delivery, "NOTIFY_CANCEL_GRACE_S", 0.01)
    call = asyncio.create_task(provider.chat_completion(_request()))
    await registry.parked.wait()
    call.cancel()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(call, 5)  # the caller has left, with the start still parked

    assert registry.events == ["start"]
    registry.release.set()
    await asyncio.gather(*notify_delivery.pending_unwatched())
    assert registry.events == ["start", "error"]


async def test_a_caught_cancellation_with_a_stalled_error_hook_waits_only_the_grace(monkeypatch):
    registry, provider = _wire(monkeypatch, park="error")
    monkeypatch.setattr(notify_delivery, "NOTIFY_CANCEL_GRACE_S", 0.01)
    inside, never = asyncio.Event(), asyncio.Event()

    async def _parked_call(_request):
        inside.set()
        await never.wait()

    monkeypatch.setattr(provider, "_guarded_completion", _parked_call)
    call = asyncio.create_task(provider.chat_completion(_request()))
    await inside.wait()
    call.cancel()  # caught in _complete_in_slot; the error hook then stalls

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(call, 5)  # released within the grace, not after the stalled hook

    assert registry.events == ["start", "error"]
    stalled = notify_delivery.pending_unwatched()
    assert len(stalled) == 1  # the unfinished delivery is retained, not dropped
    registry.release.set()
    await asyncio.gather(*stalled)
    assert not notify_delivery.pending_unwatched()


async def test_a_cancelled_caller_behind_an_unfinished_start_waits_no_second_grace(monkeypatch):
    graces: list[object] = []

    async def _counting_grace(task, timeout):
        graces.append(task)

    monkeypatch.setattr(notify_delivery, "_await_grace", _counting_grace)
    release, ran = asyncio.Event(), asyncio.Event()
    attempt = notify_delivery.AttemptState()
    attempt.last = asyncio.ensure_future(release.wait())  # the start, still unfinished

    async def _terminal() -> None:
        ran.set()

    with pytest.raises(asyncio.CancelledError):
        await notify_delivery.deliver_terminal(attempt, _terminal(), cancelled=True)

    assert graces == []  # the caller left at once, no grace spent on the doomed wait
    assert not ran.is_set()  # ordering holds: the terminal is still chained behind the start
    retained = notify_delivery.pending_unwatched()
    assert len(retained) == 1
    release.set()
    await asyncio.gather(*retained)
    assert ran.is_set()


async def test_a_delivery_cancelled_while_waiting_on_prev_closes_its_coroutine():
    release = asyncio.Event()
    prev = asyncio.ensure_future(release.wait())

    async def _notify() -> None:
        raise AssertionError("must not run")

    coro = _notify()
    task = asyncio.ensure_future(notify_delivery._after(prev, coro))
    await asyncio.sleep(0)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    assert coro.cr_frame is None  # closed, so no "never awaited" warning
    release.set()
    await prev


async def test_start_and_terminal_share_one_cancellation_deadline(monkeypatch):
    """A start that ends late in its grace leaves the terminal only the rest of it, never a second full grace."""
    monkeypatch.setattr(notify_delivery, "NOTIFY_CANCEL_GRACE_S", 1.0)
    clock = FakeClock(100.0)
    monkeypatch.setattr(notify_delivery, "_now", clock)
    attempt = notify_delivery.AttemptState()
    release_start, release_terminal = asyncio.Event(), asyncio.Event()
    graces: list[float] = []

    async def _fake_grace(task: asyncio.Task, timeout: float) -> None:
        graces.append(timeout)
        if len(graces) == 1:  # the start ends late in its grace
            release_start.set()
            await task
            clock.advance(0.75)
        else:  # the terminal stalls past what is left
            raise asyncio.TimeoutError

    monkeypatch.setattr(notify_delivery, "_await_grace", _fake_grace)

    async def _start() -> None:
        await release_start.wait()

    async def _terminal() -> None:
        await release_terminal.wait()

    assert await notify_delivery.deliver(_start(), attempt, cancelled=True)
    await notify_delivery.deliver(_terminal(), attempt, cancelled=True)
    assert graces == [pytest.approx(1.0), pytest.approx(0.25)]  # the rest of one grace, not a second full one
    release_terminal.set()
    await asyncio.gather(*notify_delivery.pending_unwatched())
