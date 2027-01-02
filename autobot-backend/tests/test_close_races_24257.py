# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A close or shutdown that meets a set-up under way leaves nothing running behind it (#24257, #22597).

It waits only so long for one that hangs. Also pinned here: a worker registry that was not read in full is never
written over, and a change it refuses changes nothing.
"""

import asyncio
import functools
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI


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
            step, module.get_worker_manager, lambda: lifespan_shutdown.stop_redis_dependent_loops(FastAPI(), _Report())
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
        "workers:\n"
        "- {id: w1, name: one, url: 'http://one.example.test'}\n"
        "- {id: w1, name: two, url: 'http://two.example.test'}\n",
    ],
    ids=["malformed", "invalid-worker", "invalid-settings", "duplicate-id"],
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


_PARTLY_READ = "workers:\n- {id: w1, name: one, url: 'http://one.example.test'}\n- {id: only-an-id}\n"


async def _partly_read_manager(tmp_path, redis_client=None):
    from services import npu_worker_manager as module

    config_file = tmp_path / "npu_workers.yaml"
    await asyncio.to_thread(config_file.write_text, _PARTLY_READ, encoding="utf-8")
    manager = module.NPUWorkerManager(config_file=config_file, redis_client=redis_client)
    await manager._load_workers_from_config()
    return manager, module


@pytest.mark.parametrize("change", ["add", "update", "remove", "load-balancing"])
@pytest.mark.asyncio
async def test_a_refused_worker_change_changes_nothing(tmp_path, change):
    redis, client = AsyncMock(), AsyncMock()
    manager, module = await _partly_read_manager(tmp_path, redis)
    manager._worker_clients["w1"] = client
    manager.test_worker_connection = AsyncMock()
    workers, settings = dict(manager._workers), manager.get_load_balancing_config()

    def _worker(worker_id):
        return module.NPUWorkerDefinition(id=worker_id, name="new", url="http://new.example.test")

    changes = {
        "add": lambda: manager.add_worker(_worker("w2")),
        "update": lambda: manager.update_worker("w1", _worker("w1")),
        "remove": lambda: manager.remove_worker("w1"),
        "load-balancing": lambda: manager.update_load_balancing_config(module.LoadBalancingConfig()),
    }
    with pytest.raises(RuntimeError, match="not read in full"):
        await changes[change]()

    assert manager._workers == workers and manager.get_load_balancing_config() is settings
    assert manager._worker_clients == {"w1": client}
    for untouched in (client.close, redis.delete, manager.test_worker_connection):
        untouched.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_route_says_why_a_worker_change_was_refused(tmp_path, monkeypatch):
    from fastapi import HTTPException

    from api import npu_workers

    manager, module = await _partly_read_manager(tmp_path)
    monkeypatch.setattr(npu_workers, "get_worker_manager", AsyncMock(return_value=manager))

    with pytest.raises(HTTPException) as refused:
        await npu_workers.update_load_balancing_config(admin_check=True, config=module.LoadBalancingConfig())

    assert "not read in full" in str(refused.value.detail)


class _Hook:
    """An object with ``async __call__``: no coroutine function to ``inspect``."""

    def __init__(self, events, name, result=None) -> None:
        self.events, self.name, self.result = events, name, result

    async def __call__(self, *_args):
        self.events.append(self.name)
        return self.result


@pytest.mark.asyncio
async def test_a_callable_object_or_a_partial_of_one_is_awaited():
    from dependency_container import AsyncServiceContainer

    events, made = [], object()
    container = AsyncServiceContainer()
    container.register_service("probe", object, factory=_Hook(events, "factory", made))
    container._services["probe"].lifecycle_hooks["on_init"] = _Hook(events, "init")
    container._services["probe"].lifecycle_hooks["on_shutdown"] = functools.partial(_Hook(events, "shutdown"))
    container.add_shutdown_hook(functools.partial(_Hook(events, "hook")))

    assert await container.get_service("probe") is made
    await container.shutdown_all_services()

    assert events == ["factory", "init", "hook", "shutdown"]


@pytest.mark.asyncio
async def test_a_pool_being_created_at_shutdown_is_not_left_behind(tmp_path):
    from utils import async_database_pool as module

    await module.close_all_async_pools()
    lookup = asyncio.create_task(module.get_async_connection_pool(str(tmp_path / "pool.db"), 1))
    await asyncio.sleep(0)  # the lookup has scheduled its builder, which has not run yet

    await module.close_all_async_pools()
    await asyncio.wait_for(lookup, timeout=10)
    await _ticks()

    assert not module._async_connection_pools


@pytest.mark.asyncio
async def test_a_client_set_up_that_hangs_does_not_hold_the_close(monkeypatch, caplog):
    from services import ai_stack_client as module

    step, events = _Step(), []
    monkeypatch.setattr(module.AIStackClient, "connect", step)
    monkeypatch.setattr(module.AIStackClient, "close", _recorder(events, "close"))
    monkeypatch.setattr(module, "SHUTDOWN_SETUP_WAIT_SECONDS", 0.05)
    module.get_ai_stack_client.set_for_test(None)
    caller = asyncio.create_task(module.get_ai_stack_client())
    try:
        await asyncio.wait_for(step.started.wait(), timeout=10)
        await asyncio.wait_for(module.close_ai_stack_client(), timeout=10)

        assert not events and "_connect_ai_stack_client" in caplog.text
    finally:
        step.release.set()
        await asyncio.gather(caller, return_exceptions=True)
        module.get_ai_stack_client.set_for_test(None)


@pytest.mark.asyncio
async def test_a_service_set_up_that_hangs_does_not_hold_the_container_shutdown(monkeypatch, caplog):
    import dependency_container

    monkeypatch.setattr(dependency_container, "SHUTDOWN_SETUP_WAIT_SECONDS", 0.05)
    hung, events = _Step(), []
    container = _container(events, {"first": hung})
    await container.get_service("second")
    build = asyncio.create_task(container.get_service("first"))
    try:
        await asyncio.wait_for(hung.started.wait(), timeout=10)
        await asyncio.wait_for(container.shutdown_all_services(), timeout=10)

        assert events == ["second"] and "first" in caplog.text
    finally:
        hung.release.set()
        await asyncio.gather(build, return_exceptions=True)
