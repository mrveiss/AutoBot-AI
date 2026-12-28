# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23426: ``peek()`` never builds; ``async_lazy_singleton`` is single-flight and cancellation-safe.

The live defect: a health probe built the NPU engine under a 2 s ``wait_for``.  The timeout cancelled the
waiter, not the build, so every poll started another multi-GB build.  Each test below is one half of a
contrast pair: the old shape fails it, the new one passes.
"""

import asyncio
import sys
import types

import pytest

from autobot_shared.singleton_factory import (
    async_lazy_singleton,
    is_peek,
    lazy_optional_singleton,
    lazy_singleton,
    peek_last_error,
    peek_module_slot,
)


class TestPeekNeverBuilds:
    def test_lazy_singleton_peek_is_none_before_and_instance_after(self):
        calls = []
        get = lazy_singleton(lambda: calls.append(1) or object())
        assert get.peek() is None
        assert get.peek() is None
        assert calls == [], "peek must never call the factory"
        built = get()
        assert get.peek() is built
        assert calls == [1]

    def test_optional_singleton_peek_never_builds_and_none_is_unbuilt(self):
        calls = []
        get = lazy_optional_singleton(lambda: calls.append(1) or "value")
        assert get.peek() is None
        assert calls == []
        assert get() == "value"
        assert get.peek() == "value"

    @pytest.mark.asyncio
    async def test_async_singleton_peek_never_builds(self):
        calls = []

        async def factory():
            calls.append(1)
            return object()

        get = async_lazy_singleton(factory)
        assert get.peek() is None
        assert calls == []
        built = await get()
        assert get.peek() is built

    def test_every_factory_peek_is_marked_and_a_plain_callable_is_not(self):
        sync_get = lazy_singleton(object)
        optional_get = lazy_optional_singleton(object)
        async_get = async_lazy_singleton(object)
        assert is_peek(sync_get.peek)
        assert is_peek(optional_get.peek)
        assert is_peek(async_get.peek)
        assert not is_peek(sync_get)
        assert not is_peek(lambda: None)

    def test_reset_makes_peek_none_again(self):
        get = lazy_singleton(object)
        get()
        get.reset()
        assert get.peek() is None


class TestPeekModuleSlot:
    def test_reads_the_slot_without_building(self, monkeypatch):
        module = types.ModuleType("slot_module_23426")
        module._slot = None
        monkeypatch.setitem(sys.modules, "slot_module_23426", module)
        peek = peek_module_slot("slot_module_23426", "_slot")
        assert is_peek(peek)
        assert peek() is None
        module._slot = "built"
        assert peek() == "built"

    def test_a_missing_slot_raises_so_a_rename_reads_down_not_idle(self, monkeypatch):
        module = types.ModuleType("slot_module_23426")
        monkeypatch.setitem(sys.modules, "slot_module_23426", module)
        with pytest.raises(AttributeError):
            peek_module_slot("slot_module_23426", "_renamed")()


class TestLastBuildError:
    def test_sync_factory_records_the_class_only_and_success_clears_it(self):
        outcomes = [RuntimeError("secret-token-in-message"), "ok"]

        def factory():
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        get = lazy_singleton(factory)
        with pytest.raises(RuntimeError):
            get()
        assert peek_last_error(get.peek) == "RuntimeError"
        assert "secret" not in str(peek_last_error(get.peek))
        assert get() == "ok"
        assert peek_last_error(get.peek) is None

    @pytest.mark.asyncio
    async def test_async_factory_records_the_class_and_reset_clears_it(self):
        async def factory():
            raise ValueError("boom")

        get = async_lazy_singleton(factory)
        with pytest.raises(ValueError):
            await get()
        assert peek_last_error(get.peek) == "ValueError"
        await get.reset()
        assert peek_last_error(get.peek) is None


class TestAsyncSingleFlight:
    @pytest.mark.asyncio
    async def test_a_cancelled_waiter_leaves_the_build_running_one_build_one_instance(self):
        """The 41-inits defect: cancel the first waiter mid-build, call again -> still ONE build."""
        calls = []
        release = asyncio.Event()

        async def factory():
            calls.append(1)
            await release.wait()
            return object()

        get = async_lazy_singleton(factory)
        first = asyncio.ensure_future(get())
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        second = asyncio.ensure_future(get())
        await asyncio.sleep(0)
        release.set()
        instance = await second
        assert len(calls) == 1, "a cancelled waiter must not cause a second build"
        assert await get() is instance

    @pytest.mark.asyncio
    async def test_a_wait_for_timeout_does_not_restart_the_build(self):
        calls = []
        release = asyncio.Event()

        async def factory():
            calls.append(1)
            await release.wait()
            return object()

        get = async_lazy_singleton(factory)
        for _ in range(3):
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(get(), timeout=0.01)
        release.set()
        instance = await get()
        assert len(calls) == 1
        assert get.peek() is instance

    @pytest.mark.asyncio
    async def test_n_concurrent_callers_share_one_build(self):
        calls = []

        async def factory():
            calls.append(1)
            await asyncio.sleep(0.01)
            return object()

        get = async_lazy_singleton(factory)
        results = await asyncio.gather(*[get() for _ in range(25)])
        assert len(calls) == 1
        assert all(r is results[0] for r in results)

    @pytest.mark.asyncio
    async def test_a_failed_build_is_cleared_and_the_next_call_retries(self):
        attempts = []

        async def factory():
            attempts.append(1)
            if len(attempts) == 1:
                raise RuntimeError("first fails")
            return "second"

        get = async_lazy_singleton(factory)
        with pytest.raises(RuntimeError):
            await get()
        assert get.peek() is None
        assert await get() == "second"
        assert len(attempts) == 2

    @pytest.mark.asyncio
    async def test_reset_drops_the_cached_instance_and_rebuilds(self):
        get = async_lazy_singleton(object)
        first = await get()
        await get.reset()
        assert get.peek() is None
        assert await get() is not first


class TestResetDuringABuild:
    @pytest.mark.asyncio
    async def test_a_reset_during_a_build_that_later_fails_leaves_the_slot_idle_not_degraded(self):
        release = asyncio.Event()

        async def factory():
            await release.wait()
            raise RuntimeError("late failure of a dropped build")

        get = async_lazy_singleton(factory)
        waiter = asyncio.ensure_future(get())
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        await get.reset()
        release.set()
        with pytest.raises(RuntimeError):
            await waiter
        assert get.peek() is None
        assert peek_last_error(get.peek) is None, "a dropped build must not mark the fresh slot degraded"
