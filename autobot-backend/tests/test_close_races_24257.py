# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A close or shutdown that meets a set-up under way leaves nothing running behind it (#24257, #22597).

Also pinned here: a worker registry that was not read in full is never written over.
"""

import asyncio

import pytest


class _Step:
    """A setup step that waits for the test to let it go."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def __call__(self, *_args, **_kwargs):
        self.started.set()
        await self.release.wait()
        return True


async def _ticks() -> None:
    for _ in range(10):
        await asyncio.sleep(0)


def _recorder(events, name):
    async def _record(*_args, **_kwargs):
        events.append(name)

    return _record


async def _close_during_setup(step, getter, close) -> None:
    """Start a build, cancel its only caller, close while it runs, then let it finish."""
    caller = asyncio.create_task(getter())
    await asyncio.wait_for(step.started.wait(), timeout=10)
    caller.cancel()
    closing = asyncio.create_task(close())
    await _ticks()
    step.release.set()
    await asyncio.wait_for(closing, timeout=10)
    await asyncio.gather(caller, return_exceptions=True)
    await _ticks()


@pytest.mark.asyncio
async def test_monitoring_that_a_build_starts_is_stopped_by_the_shutdown(monkeypatch):
    from initialization import lifespan_shutdown
    from services import npu_worker_manager as module

    step, events = _Step(), []
    monkeypatch.setattr(module.NPUWorkerManager, "ensure_initialized", step)
    monkeypatch.setattr(module.NPUWorkerManager, "start_health_monitoring", _recorder(events, "start"))
    monkeypatch.setattr(module.NPUWorkerManager, "stop_health_monitoring", _recorder(events, "stop"))
    module.get_worker_manager.set_for_test(None)

    class _Report:
        def failed(self, name, error):
            events.append(f"failed: {name}")

    try:
        await _close_during_setup(
            step, module.get_worker_manager, lambda: lifespan_shutdown.stop_redis_dependent_loops(_Report())
        )
        assert events[:2] == ["start", "stop"]
    finally:
        module.get_worker_manager.set_for_test(None)


@pytest.mark.asyncio
async def test_the_orchestrator_is_shut_down_after_its_setup_and_not_during_it(monkeypatch):
    import orchestrator

    step, events = _Step(), []

    class _Orchestrator:
        async def initialize(self):
            await step()
            events.append("initialised")

    instance = _Orchestrator()
    instance.shutdown = _recorder(events, "shutdown")
    monkeypatch.setattr(orchestrator, "_orchestrator_instance", instance)
    await orchestrator.get_orchestrator.reset()
    try:
        await _close_during_setup(step, orchestrator.get_orchestrator, orchestrator.shutdown_orchestrator)
        assert events == ["initialised", "shutdown"]
        assert orchestrator.get_orchestrator.peek() is None
    finally:
        await orchestrator.get_orchestrator.reset()


@pytest.mark.asyncio
async def test_an_agent_client_still_being_set_up_is_cleaned_up(monkeypatch):
    from agents import agent_client as module

    step, events = _Step(), []
    monkeypatch.setattr(module.AgentClient, "initialize", step)
    monkeypatch.setattr(module.AgentClient, "cleanup", _recorder(events, "cleanup"))
    module.get_agent_client.set_for_test(None)
    try:
        await _close_during_setup(step, module.get_agent_client, module.cleanup_agent_client)
        assert events == ["cleanup"]
        assert module.get_agent_client.peek() is None
    finally:
        module.get_agent_client.set_for_test(None)


@pytest.mark.asyncio
async def test_an_ai_stack_client_still_connecting_is_closed(monkeypatch):
    from services import ai_stack_client as module

    step, events = _Step(), []
    monkeypatch.setattr(module.AIStackClient, "connect", step)
    monkeypatch.setattr(module.AIStackClient, "close", _recorder(events, "close"))
    module.get_ai_stack_client.set_for_test(None)
    try:
        await _close_during_setup(step, module.get_ai_stack_client, module.close_ai_stack_client)
        assert events == ["close"]
        assert module.get_ai_stack_client.peek() is None
    finally:
        module.get_ai_stack_client.set_for_test(None)


def _container(events, hooks):
    """Services ``first`` and ``second``; each records its shutdown, ``hooks`` are their set-ups."""
    from dependency_container import AsyncServiceContainer

    container = AsyncServiceContainer()
    for name in ("first", "second"):
        container.register_service(name, object, factory=object)
        container._services[name].lifecycle_hooks["on_shutdown"] = _recorder(events, name)
        if name in hooks:
            container._services[name].lifecycle_hooks["on_init"] = hooks[name]
    return container


@pytest.mark.asyncio
async def test_a_service_requested_while_shutdown_waits_for_another_is_shut_down_too():
    first, second, events = _Step(), _Step(), []
    container = _container(events, {"first": first, "second": second})
    build_second = asyncio.create_task(container.get_service("second"))
    await asyncio.wait_for(second.started.wait(), timeout=10)
    shutdown = asyncio.create_task(container.shutdown_all_services())
    await _ticks()
    build_first = asyncio.create_task(container.get_service("first"))
    await asyncio.wait_for(first.started.wait(), timeout=10)

    second.release.set()
    await _ticks()
    first.release.set()
    await asyncio.wait_for(asyncio.gather(build_first, build_second, shutdown), timeout=10)

    assert sorted(events) == ["first", "second"]
    assert not container._instances and not container._initialized_services


@pytest.mark.asyncio
async def test_a_service_requested_by_a_shutdown_hook_is_shut_down_too():
    first, events, late = _Step(), [], []
    container = _container(events, {"first": first})
    await container.get_service("second")

    async def _ask_for_first(_instance):
        events.append("second")
        late.append(asyncio.create_task(container.get_service("first")))
        await asyncio.sleep(0)

    container._services["second"].lifecycle_hooks["on_shutdown"] = _ask_for_first
    shutdown = asyncio.create_task(container.shutdown_all_services())
    await asyncio.wait_for(first.started.wait(), timeout=10)
    await _ticks()
    first.release.set()
    await asyncio.wait_for(asyncio.gather(shutdown, *late), timeout=10)

    assert events == ["second", "first"]
    assert not container._instances and not container._initialized_services


@pytest.mark.parametrize(
    "content",
    [
        "workers: [unclosed",
        "workers:\n- id: only-an-id\n",
        "load_balancing:\n  strategy: no-such-strategy\n",
    ],
    ids=["malformed", "invalid-worker", "invalid-settings"],
)
@pytest.mark.asyncio
async def test_a_registry_that_was_not_read_in_full_is_never_written_over(tmp_path, content):
    from services import npu_worker_manager as module

    config_file = tmp_path / "npu_workers.yaml"
    await asyncio.to_thread(config_file.write_text, content, encoding="utf-8")
    manager = module.NPUWorkerManager(config_file=config_file)
    await manager._load_workers_from_config()

    with pytest.raises(RuntimeError, match="not read in full"):
        await manager.update_load_balancing_config(module.LoadBalancingConfig())
    assert await asyncio.to_thread(config_file.read_text, encoding="utf-8") == content


@pytest.mark.asyncio
async def test_a_registry_that_was_read_is_saved(tmp_path):
    from services import npu_worker_manager as module

    config_file = tmp_path / "npu_workers.yaml"
    await asyncio.to_thread(config_file.write_text, "workers:\n", encoding="utf-8")
    manager = module.NPUWorkerManager(config_file=config_file)
    await manager._load_workers_from_config()

    await manager.update_load_balancing_config(module.LoadBalancingConfig())

    assert "load_balancing" in await asyncio.to_thread(config_file.read_text, encoding="utf-8")
