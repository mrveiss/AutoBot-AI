# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23426: a health probe reads singleton state and never builds the singleton.

The live defect: the ``search`` probe awaited a lazy getter, so every ~62 s poll started another multi-GB
NPU-engine build (41 starts, 0 completions).  Each test pairs the old failing shape with the new passing one.
"""

import asyncio

import pytest

from api.system_health import (
    _reset_probes_for_testing,
    _restore_probes_for_testing,
    collect_system_health,
    probe_app_state,
    probe_singleton,
    register_singleton_probe,
)
from autobot_shared.singleton_factory import _PEEK_MARKER, async_lazy_singleton, lazy_singleton


@pytest.fixture
def isolated_probes():
    previous = _reset_probes_for_testing()
    yield
    _restore_probes_for_testing(previous)


class TestRegistrationRejectsGetters:
    def test_a_plain_callable_is_rejected(self):
        with pytest.raises(TypeError, match="peek"):
            probe_singleton("toy", lambda: object())

    def test_the_getter_itself_is_rejected_only_its_peek_is_accepted(self):
        get = lazy_singleton(object)
        with pytest.raises(TypeError):
            probe_singleton("toy", get)
        assert probe_singleton("toy", get.peek) is not None

    def test_a_coroutine_function_is_rejected(self):
        get = async_lazy_singleton(object)
        with pytest.raises(TypeError):
            register_singleton_probe("toy", get)

    def test_the_async_getter_keyword_is_gone(self):
        get = lazy_singleton(object)
        with pytest.raises(TypeError):
            probe_singleton("toy", get.peek, async_getter=True)


class TestProbeStates:
    def test_unbuilt_is_idle_and_built_is_ok(self):
        get = lazy_singleton(object)
        probe = probe_singleton("toy", get.peek)
        assert asyncio.run(probe(None)).status == "idle"
        get()
        assert asyncio.run(probe(None)).status == "ok"

    def test_a_recorded_build_error_is_degraded_with_the_class_only(self):
        def factory():
            raise ConnectionError("connection string with a private credential")

        get = lazy_singleton(factory)
        with pytest.raises(ConnectionError):
            get()
        result = asyncio.run(probe_singleton("toy", get.peek)(None))
        assert result.status == "degraded"
        assert "ConnectionError" in (result.detail or "")
        assert "private credential" not in (result.detail or "")
        assert "connection string" not in (result.detail or "")

    def test_a_probe_run_never_increments_the_build_counter(self):
        builds = []
        get = lazy_singleton(lambda: builds.append(1) or object())
        probe = probe_singleton("toy", get.peek)
        for _ in range(5):
            asyncio.run(probe(None))
        assert builds == []


class TestTheFortyOneInitsRegression:
    def test_repeated_health_polls_against_a_slow_initialize_start_zero_builds(self, isolated_probes):
        started = []

        async def slow_initialize():
            started.append(1)
            await asyncio.sleep(30)
            return object()

        get = async_lazy_singleton(slow_initialize)
        register_singleton_probe("search", get.peek)

        async def poll_many():
            return [await collect_system_health() for _ in range(5)]

        polls = asyncio.run(poll_many())
        assert started == [], "a health poll must never start the engine build"
        assert all(p.components[0].status == "idle" for p in polls)

    def test_the_incident_shape_one_build_across_timeouts_second_get_and_polls(self, isolated_probes):
        """wait_for(get(), 0.05) times out, a second get() joins, health polls run meanwhile: ONE build."""
        started = []

        async def slow_initialize():
            started.append(1)
            await asyncio.sleep(0.4)
            return object()

        get = async_lazy_singleton(slow_initialize)
        register_singleton_probe("search", get.peek)

        async def scenario():
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(get(), timeout=0.05)
            second = asyncio.ensure_future(get())
            polls = [await collect_system_health() for _ in range(3)]
            instance = await second
            return polls, instance

        polls, instance = asyncio.run(scenario())
        assert started == [1], "exactly one build: the timeout, the second get and the polls start none"
        assert all(p.components[0].status == "idle" for p in polls), "polls during the build only read state"
        assert get.peek() is instance


class TestNoExceptionMessageInThePublicResponse:
    def test_a_raising_peek_reports_the_class_only(self):
        def peek():
            raise RuntimeError("connect failed: connection string with a private credential")

        setattr(peek, _PEEK_MARKER, True)
        result = asyncio.run(probe_singleton("toy", peek)(None))
        assert result.status == "down"
        assert result.detail == "probe error: RuntimeError"

    def test_a_raising_app_state_attribute_reports_the_class_only(self):
        class _State:
            reads = 0

            @property
            def svc(self):
                _State.reads += 1
                if _State.reads > 1:  # the hasattr() check passes, the real read raises
                    raise RuntimeError("secret path /home/user/.key")
                return object()

        class _App:
            state = _State()

        class _Request:
            app = _App()

        result = asyncio.run(probe_app_state("toy", "svc")(_Request()))
        assert result.status == "down"
        assert result.detail == "probe error: RuntimeError"
