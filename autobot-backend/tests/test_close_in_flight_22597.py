# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A close, shutdown or reset that meets a set-up or replacement still under way (#22597).

Each test holds the step in flight with an event, so the order of events is the test's and not the clock's.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from autobot_shared.single_flight import SingleFlight


class _Gate:
    """A step that says it has started and waits to be let go."""

    def __init__(self, result=None) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.result = result

    async def __call__(self, *_args, **_kwargs):
        self.started.set()
        await self.release.wait()
        return self.result


async def _begin(coroutine, gate: _Gate) -> asyncio.Task:
    task = asyncio.create_task(coroutine)
    await asyncio.wait_for(gate.started.wait(), timeout=10)
    return task


@pytest.mark.asyncio
async def test_a_task_a_close_gave_up_on_learns_of_it_and_is_joined_by_nobody():
    flight: SingleFlight[str, bool] = SingleFlight()
    gate = _Gate()

    async def _factory():
        await gate()
        return flight.abandoned()

    caller = await _begin(flight.run("key", _factory), gate)
    await flight.abandon(0, "probe")

    assert flight.live("key") is None
    gate.release.set()
    assert await asyncio.wait_for(caller, timeout=10) is True


@pytest.mark.asyncio
async def test_a_task_that_ends_within_the_wait_is_not_given_up():
    flight: SingleFlight[str, bool] = SingleFlight()
    gate = _Gate()

    async def _factory():
        await gate()
        return flight.abandoned()

    caller = await _begin(flight.run("key", _factory), gate)
    closing = asyncio.create_task(flight.abandon(10, "probe"))
    gate.release.set()

    await asyncio.wait_for(closing, timeout=10)
    assert await caller is False


@pytest.mark.asyncio
async def test_a_caller_is_not_handed_a_session_that_a_close_is_closing(monkeypatch):
    from autobot_shared.http_client_manager import HTTPClientManager

    monkeypatch.setattr(HTTPClientManager, "_instance", None)
    monkeypatch.setattr(HTTPClientManager, "_lock", asyncio.Lock())
    manager, opening, cleanup = HTTPClientManager(), _Gate(), _Gate()
    session = SimpleNamespace(closed=False, close=cleanup)

    async def _create():
        await opening()
        manager._session = session

    monkeypatch.setattr(manager, "_create_session", _create)
    caller = await _begin(manager.get_session(), opening)
    closing = asyncio.create_task(manager.close())
    await asyncio.sleep(0)  # the close is queued on the lock the set-up holds

    opening.release.set()
    with pytest.raises(RuntimeError, match="closed"):
        await asyncio.wait_for(caller, timeout=10)

    assert cleanup.started.is_set() and not closing.done(), "the caller came back while the close was under way"
    cleanup.release.set()
    await asyncio.wait_for(closing, timeout=10)


@pytest.mark.parametrize("wait", [10, 0], ids=["the set-up ends first", "the close gives up"])
@pytest.mark.asyncio
async def test_a_memory_graph_closed_during_its_set_up_is_not_ready_and_keeps_no_client(monkeypatch, wait):
    from autobot_memory_graph import core as module

    client = SimpleNamespace(aclose=AsyncMock())
    connect = _Gate(client)
    monkeypatch.setattr(module, "get_async_redis_client", connect)
    monkeypatch.setattr(module, "SHUTDOWN_SETUP_WAIT_SECONDS", wait)
    graph = module.AutoBotMemoryGraphCore()
    monkeypatch.setattr(graph, "_create_search_indexes", AsyncMock())
    setup = await _begin(graph.initialize(), connect)

    closing = asyncio.create_task(graph.close())
    if wait:
        connect.release.set()
    await asyncio.wait_for(closing, timeout=10)
    connect.release.set()
    await asyncio.wait_for(setup, timeout=10)

    assert not graph.initialized
    client.aclose.assert_awaited()


@pytest.mark.parametrize("wait", [10, 0], ids=["the set-up ends first", "the close gives up"])
@pytest.mark.asyncio
async def test_a_knowledge_base_closed_during_its_set_up_is_not_left_initialised(monkeypatch, wait):
    from knowledge import base as module

    monkeypatch.setattr(module, "SHUTDOWN_SETUP_WAIT_SECONDS", wait)
    knowledge_base = module.KnowledgeBaseCore.__new__(module.KnowledgeBaseCore)
    knowledge_base.initialized = False
    knowledge_base._init_flight = SingleFlight()
    knowledge_base._init_connection_vars()
    last_step = _Gate()

    async def _vector_store():
        knowledge_base.vector_store = object()

    for name in ("_init_redis_connections", "_configure_llama_index"):
        monkeypatch.setattr(knowledge_base, name, AsyncMock(), raising=False)
    monkeypatch.setattr(knowledge_base, "_init_vector_store", _vector_store, raising=False)
    monkeypatch.setattr(knowledge_base, "_init_ownership_manager", last_step, raising=False)
    setup = await _begin(knowledge_base.initialize(), last_step)

    closing = asyncio.create_task(knowledge_base.close())
    if wait:
        last_step.release.set()
    await asyncio.wait_for(closing, timeout=10)
    last_step.release.set()
    await asyncio.wait_for(setup, timeout=10)

    assert not knowledge_base.initialized and knowledge_base.vector_store is None


@pytest.mark.asyncio
async def test_a_service_whose_init_hook_fails_is_closed():
    from dependency_container import AsyncServiceContainer

    instance = SimpleNamespace(close=AsyncMock())
    container = AsyncServiceContainer()
    container.register_service("probe", object, factory=lambda: instance)
    container._services["probe"].lifecycle_hooks["on_init"] = AsyncMock(side_effect=ConnectionError("down"))

    with pytest.raises(ConnectionError):
        await container.get_service("probe")

    instance.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_lookup_that_joined_a_build_the_shutdown_then_closed_is_told_so():
    from dependency_container import AsyncServiceContainer

    hook, closing_step = _Gate(), _Gate()
    instance = SimpleNamespace(close=closing_step)
    container = AsyncServiceContainer()
    container.register_service("probe", object, factory=lambda: instance)
    container._services["probe"].lifecycle_hooks["on_init"] = hook
    first = await _begin(container.get_service("probe"), hook)
    shutdown = asyncio.create_task(container.shutdown_all_services())
    await asyncio.sleep(0)  # the shutdown is waiting for the build before the late caller joins it
    late = asyncio.create_task(container.get_service("probe"))
    await asyncio.sleep(0)

    hook.release.set()
    await asyncio.wait_for(closing_step.started.wait(), timeout=10)
    with pytest.raises(RuntimeError, match="shutting down"):
        await asyncio.wait_for(late, timeout=10)

    closing_step.release.set()
    await asyncio.wait_for(asyncio.gather(shutdown, first, return_exceptions=True), timeout=10)


class _KnowledgeBase:
    """Stands in for the knowledge base: one set-up per instance, held by the test."""

    def __init__(self) -> None:
        self.initialized = False
        self.gate = _Gate()
        self._init_flight: SingleFlight[None, bool] = SingleFlight()

    async def initialize(self) -> bool:
        return await self._init_flight.run(None, self._set_up)

    async def _set_up(self) -> bool:
        await self.gate()
        self.initialized = True
        return True


@pytest.fixture
def factory(monkeypatch):
    import knowledge_factory as module

    monkeypatch.setattr(module, "_knowledge_base_instance", None)
    monkeypatch.setattr(module, "_kb_under_construction", None)
    monkeypatch.setattr(module, "_kb_dropped", None)
    monkeypatch.setattr(module, "_knowledge_base_lock", asyncio.Lock())
    monkeypatch.setattr(module, "_last_kb_init_failure", 0.0)
    return module


async def _cancelled_app_state_set_up(factory) -> _KnowledgeBase:
    """A knowledge base on app state whose first caller gave up while it was being set up."""
    held = _KnowledgeBase()
    caller = asyncio.create_task(factory._try_initialize_existing_kb(held))
    await asyncio.wait_for(held.gate.started.wait(), timeout=10)
    caller.cancel()
    await asyncio.gather(caller, return_exceptions=True)
    return held


@pytest.mark.parametrize("reset", [False, True], ids=["refresh", "reset-then-create"])
@pytest.mark.asyncio
async def test_a_set_up_left_running_ends_before_another_instance_is_built(factory, reset):
    held = await _cancelled_app_state_set_up(factory)
    if reset:
        factory.reset_knowledge_base()

    dropping = asyncio.create_task(factory._drop_construction())
    await asyncio.sleep(0)
    assert not dropping.done(), "a second set-up could begin beside the first"

    held.gate.release.set()
    await asyncio.wait_for(dropping, timeout=10)
    assert factory._kb_under_construction is None and factory._kb_dropped is None


@pytest.mark.asyncio
async def test_a_lookup_joins_a_runner_replacement_instead_of_taking_the_old_one(monkeypatch):
    from services.knowledge import autonomous_loop as module

    read = _Gate()

    class _Runner:
        def __init__(self, llm, **_settings) -> None:
            self._llm, self._running = llm, False

        async def restore_state(self):
            await read()

    old = SimpleNamespace(_llm=None, _running=False)
    monkeypatch.setattr(module, "AutonomousLoopRunner", _Runner)
    monkeypatch.setattr(module, "_loop_orchestrator", old)
    monkeypatch.setattr(module, "_loop_flight", SingleFlight())
    replacing = await _begin(module.get_loop_runner(object()), read)

    rejecting = asyncio.create_task(module.get_loop_runner(None))
    await asyncio.sleep(0)
    assert not rejecting.done(), "the old runner was handed out while it was being replaced"

    read.release.set()
    new, seen = await asyncio.wait_for(asyncio.gather(replacing, rejecting), timeout=10)
    assert seen is new and new is not old


@pytest.mark.asyncio
async def test_a_pool_asked_for_during_teardown_is_made_afterwards_and_stays_registered(tmp_path):
    from utils import async_database_pool as module

    await module.close_all_async_pools()
    first = await module.get_async_connection_pool(str(tmp_path / "a.db"), 1)
    closing_step = _Gate()
    first.close_all = closing_step
    teardown = await _begin(module.close_all_async_pools(), closing_step)

    lookup = asyncio.create_task(module.get_async_connection_pool(str(tmp_path / "b.db"), 1))
    await asyncio.sleep(0)
    assert not lookup.done(), "a pool made now would be closed and dropped with the others"

    closing_step.release.set()
    await asyncio.wait_for(teardown, timeout=10)
    second = await asyncio.wait_for(lookup, timeout=10)
    assert list(module._async_connection_pools.values()) == [second]
    await module.close_all_async_pools()


@pytest.mark.parametrize("known", [True, False], ids=["a worker in the registry", "a new worker"])
@pytest.mark.asyncio
async def test_a_partly_read_registry_refuses_a_new_worker_before_it_is_paired(tmp_path, known):
    from services import npu_worker_manager as module

    manager = module.NPUWorkerManager(config_file=tmp_path / "npu_workers.yaml")
    manager._config_unread = True
    manager._workers = {"w1": object()}

    if known:
        manager.require_config_read(unless_known="w1")
    else:
        with pytest.raises(module.RegistryNotReadError):
            manager.require_config_read(unless_known="w2")
