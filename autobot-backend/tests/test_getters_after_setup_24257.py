# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Shared getters hand out an instance only once its setup has finished (#24257, #22597).

Each kind of move is driven through its real getter: a second caller during setup, a failed setup followed by
a good one, and a first caller that is cancelled. The places that keep a degraded object on purpose are pinned too.
"""

import asyncio
import importlib
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import pytest_asyncio


@pytest_asyncio.fixture(autouse=True)
async def _no_shared_search_or_rag_service():
    yield
    from services.rag_service import get_rag_service
    from utils.gpu_vector_search import _shared_hybrid_search

    await get_rag_service.reset()
    await _shared_hybrid_search.reset()


class _Setup:
    """A setup step that waits for the test to let it go, and can be told to fail."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.fail = False
        self.runs = 0

    async def __call__(self, *_args, **_kwargs):
        self.runs += 1
        self.started.set()
        await self.release.wait()
        if self.fail:
            raise ConnectionError("store down")
        return object()


async def _singleton_getter(monkeypatch, setup):
    """A singleton-factory getter over a class with its own ``initialize``."""
    from services import security_memory_integration as module

    async def _initialize(integration):
        integration.ready = await setup()

    monkeypatch.setattr(module.SecurityMemoryIntegration, "initialize", _initialize)
    module.get_security_memory_integration.set_for_test(None)
    return module.get_security_memory_integration, lambda integration: integration.ready


async def _store_getter(monkeypatch, setup):
    """A single awaited value behind ``SingleFlight``."""
    import utils.async_chromadb_client as chroma
    from memory.trajectory_store import TrajectoryStore

    class _Client:
        async def get_or_create_collection(self, **_kwargs):
            return await setup()

    async def _client():
        return _Client()

    monkeypatch.setattr(chroma, "get_async_chromadb_client", _client)
    store = TrajectoryStore()
    return store._get_collection, lambda collection: collection


async def _gateway_getter(monkeypatch, setup):
    """The Gateway, whose setup is ``start()``."""
    import agents.agent_orchestration as orchestration
    from services.gateway import gateway as module

    def _no_coordinator():
        raise RuntimeError("no coordinator in this test")

    async def _start(gateway):
        gateway.ready = await setup()

    monkeypatch.setattr(orchestration, "get_distributed_agent_coordinator", _no_coordinator)
    monkeypatch.setattr(module.Gateway, "start", _start)
    module.get_gateway.set_for_test(None)
    return module.get_gateway, lambda gateway: gateway.ready


async def _provider_getter(monkeypatch, setup):
    """A classmethod getter that keeps its class attributes."""
    from services.memory.external_provider_factory import ExternalProviderFactory, ProviderType

    class _Provider:
        ready = None

        async def initialize(self):
            self.ready = await setup()

    monkeypatch.setattr(ExternalProviderFactory, "_external_provider", None)
    monkeypatch.setattr(ExternalProviderFactory, "_provider_type", None)
    monkeypatch.setattr(ExternalProviderFactory, "_create_provider", lambda _type: _Provider())
    return lambda: ExternalProviderFactory.get_provider(ProviderType.REDIS), lambda provider: provider.ready


async def _knowledge_base_getter(monkeypatch, setup):
    """An object's own ``initialize``, which answers False on failure."""
    from autobot_shared.single_flight import SingleFlight
    from knowledge.base import KnowledgeBaseCore

    knowledge_base = KnowledgeBaseCore.__new__(KnowledgeBaseCore)
    knowledge_base.initialized = False
    knowledge_base._init_flight = SingleFlight()

    async def _connect():
        knowledge_base.ready = await setup()

    async def _vector_store():
        knowledge_base.vector_store = object()

    async def _nothing():
        return None

    knowledge_base._init_redis_connections = _connect
    knowledge_base._init_vector_store = _vector_store
    for name in ("_configure_llama_index", "_init_ownership_manager", "_cleanup_on_failure"):
        setattr(knowledge_base, name, _nothing)

    async def _get():
        if not await knowledge_base.initialize():
            raise RuntimeError("not set up")
        return knowledge_base

    return _get, lambda instance: instance.ready


async def _container_getter(monkeypatch, setup):
    """A container service whose init hook is its setup."""
    from dependency_container import AsyncServiceContainer

    class _Service:
        ready = None

    async def _hook(service):
        service.ready = await setup()

    container = AsyncServiceContainer()
    container.register_service("probe", _Service, factory=_Service)
    container._services["probe"].lifecycle_hooks["on_init"] = _hook
    return lambda: container.get_service("probe"), lambda service: service.ready


async def _rag_service_getter(monkeypatch, setup):
    """The RAG service, whose ``initialize`` answers False on failure."""
    from services import rag_service as module

    async def _initialize(service):
        service.ready = await setup()
        return True

    monkeypatch.setattr(module.RAGService, "initialize", _initialize)
    await module.get_rag_service.reset()
    knowledge_base = MagicMock()
    return lambda: module.get_rag_service(knowledge_base), lambda service: service.ready


async def _hybrid_search_getter(monkeypatch, setup):
    """The hybrid vector search, an ``AsyncInitializable``."""
    from utils import gpu_vector_search as module

    async def _initialize_impl(search):
        search.ready = await setup()
        return True

    monkeypatch.setattr(module.HybridVectorSearch, "_initialize_impl", _initialize_impl)
    await module._shared_hybrid_search.reset()
    return module.get_hybrid_vector_search, lambda search: search.ready


GETTERS = [
    _rag_service_getter,
    _hybrid_search_getter,
    _singleton_getter,
    _store_getter,
    _gateway_getter,
    _provider_getter,
    _knowledge_base_getter,
    _container_getter,
]


@pytest.mark.parametrize("build", GETTERS)
@pytest.mark.asyncio
async def test_a_second_caller_waits_for_the_finished_object(monkeypatch, build):
    setup = _Setup()
    getter, ready = await build(monkeypatch, setup)
    first = asyncio.create_task(getter())
    await setup.started.wait()
    second = asyncio.create_task(getter())
    await asyncio.sleep(0)
    assert not second.done(), "handed out before the setup finished"

    setup.release.set()
    a, b = await asyncio.gather(first, second)
    assert a is b and ready(a) is not None
    assert setup.runs == 1


@pytest.mark.parametrize("build", GETTERS)
@pytest.mark.asyncio
async def test_a_failed_setup_leaves_nothing_and_the_next_call_tries_again(monkeypatch, build):
    setup = _Setup()
    setup.release.set()
    setup.fail = True
    getter, ready = await build(monkeypatch, setup)
    with pytest.raises((ConnectionError, RuntimeError)):
        await getter()

    setup.fail = False
    assert ready(await getter()) is not None
    assert setup.runs == 2


@pytest.mark.parametrize("build", GETTERS)
@pytest.mark.asyncio
async def test_a_cancelled_first_caller_does_not_cancel_the_setup(monkeypatch, build):
    setup = _Setup()
    getter, ready = await build(monkeypatch, setup)
    first = asyncio.create_task(getter())
    await setup.started.wait()
    second = asyncio.create_task(getter())
    await asyncio.sleep(0)

    first.cancel()
    await asyncio.wait((first,))
    setup.release.set()
    assert ready(await second) is not None
    assert setup.runs == 1


@pytest.mark.parametrize(
    "module_name,class_name,getter_name",
    [
        ("services.semantic_query_cache", "SemanticQueryCache", "get_semantic_query_cache"),
        ("services.topic_retrieval_cache", "TopicRetrievalCache", "get_topic_retrieval_cache"),
    ],
)
@pytest.mark.asyncio
async def test_a_cache_without_chroma_is_handed_out_degraded_and_not_retried(
    monkeypatch, module_name, class_name, getter_name
):
    """A stated exception to "nothing is kept": a miss is cheaper than a connect that fails per query."""
    module = importlib.import_module(module_name)
    attempts = []

    async def _no_collection(_self):
        attempts.append(1)

    monkeypatch.setattr(getattr(module, class_name), "_get_or_create_collection", _no_collection)
    getter = getattr(module, getter_name)
    getter.set_for_test(None)
    try:
        cache = await getter()
        assert await getter() is cache
        assert not cache.is_initialized
        assert len(attempts) == 1
    finally:
        getter.set_for_test(None)


@pytest.mark.asyncio
async def test_the_learning_engine_getter_builds_an_initialised_engine(monkeypatch):
    import autobot_shared.redis_client as redis_client
    from api import analytics_pattern_learning as module

    async def _no_redis(*_args, **_kwargs):
        return None

    monkeypatch.setattr(redis_client, "get_async_redis_client", _no_redis)
    module.get_learning_engine.set_for_test(None)
    try:
        engine = await module.get_learning_engine()
        assert engine.is_initialized
        assert await engine.initialize() is True
    finally:
        module.get_learning_engine.set_for_test(None)


@pytest.mark.asyncio
async def test_the_sync_service_is_built_when_only_the_rag_optimizer_fails(monkeypatch):
    from services import knowledge_sync_service as module

    class _Incremental:
        async def initialize(self):
            return True

        def get_sync_status(self):
            return {}

    async def _broken_optimizer():
        raise RuntimeError("RAG optimizer setup failed")

    monkeypatch.setattr(module, "IncrementalKnowledgeSync", _Incremental)
    monkeypatch.setattr(module, "get_rag_optimizer", _broken_optimizer)
    module.get_sync_service.set_for_test(None)
    try:
        service = await module.get_sync_service()
        assert service.rag_optimizer is None
        assert service.get_sync_status()["sync_history_count"] == 0
    finally:
        module.get_sync_service.set_for_test(None)


@pytest.mark.parametrize("make_broken", ["unreadable", "unwritable"])
@pytest.mark.asyncio
async def test_the_worker_manager_runs_with_an_empty_registry_without_its_config_file(
    monkeypatch, tmp_path, make_broken
):
    from services import npu_worker_manager as module

    blocker = tmp_path / "blocker"
    if make_broken == "unreadable":
        blocker.mkdir()  # exists, and cannot be opened as a file
        config_file = blocker
    else:
        await asyncio.to_thread(blocker.write_text, "", encoding="utf-8")  # a file where a directory belongs
        config_file = blocker / "npu_workers.yaml"
    monkeypatch.setattr(module, "NPU_WORKERS_CONFIG", config_file)
    module.get_worker_manager.set_for_test(None)
    manager = None
    try:
        manager = await module.get_worker_manager()
        assert manager._workers == {}
    finally:
        module.get_worker_manager.set_for_test(None)
        if manager is not None:
            manager._pulse_task.cancel()
            await manager.stop_health_monitoring()


@pytest.mark.asyncio
async def test_the_cache_manager_tries_redis_once(monkeypatch):
    """A repeat is not cheap while the circuit breaker is closed, and this is on every cache call."""
    from utils import advanced_cache_manager as module

    attempts = []

    async def _no_redis(*_args, **_kwargs):
        attempts.append(1)

    monkeypatch.setattr(module, "get_redis_client", lambda **_kwargs: None)
    monkeypatch.setattr(module, "get_async_redis_client", _no_redis)
    cache = module.AdvancedCacheManager()
    await cache._ensure_redis_client()
    await cache._ensure_redis_client()
    assert cache.redis_client is None
    assert len(attempts) == 1


@pytest.mark.asyncio
async def test_a_chunker_whose_model_failed_to_load_is_not_handed_out(monkeypatch):
    """The old getter stored the chunker before loading its model, so a failure stayed for good."""
    import utils.semantic_chunker as chunkers
    from api.codebase_analytics import npu_embeddings

    class _Chunker:
        loads = 0

        async def load_embedding_model(self):
            self.loads += 1
            if self.loads == 1:
                raise OSError("no model")

    chunker = _Chunker()
    monkeypatch.setattr(chunkers, "get_semantic_chunker", lambda: chunker)
    npu_embeddings._loaded_semantic_chunker.set_for_test(None)
    try:
        assert await npu_embeddings._get_semantic_chunker() is None
        assert await npu_embeddings._get_semantic_chunker() is chunker
        assert chunker.loads == 2
    finally:
        npu_embeddings._loaded_semantic_chunker.set_for_test(None)


@pytest.mark.asyncio
async def test_an_orchestrator_the_sync_accessor_built_is_initialised_before_it_is_handed_out(monkeypatch):
    import orchestrator

    class _Orchestrator:
        ready = False

        async def initialize(self):
            self.ready = True

    built = _Orchestrator()
    monkeypatch.setattr(orchestrator, "_orchestrator_instance", built)
    await orchestrator.get_orchestrator.reset()
    try:
        assert await orchestrator.get_orchestrator() is built
        assert built.ready
    finally:
        await orchestrator.get_orchestrator.reset()


@pytest.mark.asyncio
async def test_a_pool_build_goes_on_when_its_first_caller_is_cancelled(tmp_path, monkeypatch):
    """The second caller shares the build under way, and two connections come from the one pool."""
    from utils import async_database_pool as module

    real, release, builds = module._create_pool, asyncio.Event(), []

    async def _held(db_path, pool_size):
        builds.append(db_path)
        await release.wait()
        return await real(db_path, pool_size)

    monkeypatch.setattr(module, "_create_pool", _held)
    path = str(tmp_path / "pool.db")
    try:
        async with asyncio.timeout(10):
            first = asyncio.create_task(module.get_async_connection_pool(path, 2))
            await asyncio.sleep(0)
            second = asyncio.create_task(module.get_async_connection_pool(path, 2))
            await asyncio.sleep(0)
            first.cancel()
            await asyncio.wait((first,))
            release.set()
            pool = await second
            assert len(builds) == 1 and await module.get_async_connection_pool(path) is pool
            async with pool.get_connection() as one, pool.get_connection() as two:
                assert one is not two
    finally:
        await module.close_all_async_pools()


@pytest.mark.asyncio
async def test_a_service_with_a_dependency_does_not_wait_on_its_own_lock():
    """One container-wide lock was taken again to build the dependency, so this never returned."""
    from dependency_container import AsyncServiceContainer

    container = AsyncServiceContainer()
    container.register_service("base", object, factory=object)
    container.register_service("top", object, factory=object, dependencies=["base"])

    assert await asyncio.wait_for(container.get_service("top"), timeout=10) is not None
    assert await container.get_service("base") is not None


@pytest.mark.asyncio
async def test_the_slm_client_is_handed_out_while_it_connects(monkeypatch):
    """A stated exception: the client answers over HTTP before ``connect()``, which swallows a failed fetch."""
    from services import slm_client as module

    seen = []

    async def _fetch(_client):
        seen.append(module.get_slm_client())
        raise ConnectionError("SLM down")

    async def _listen(_client):
        return None

    monkeypatch.setattr(module, "_slm_client", None)
    monkeypatch.setattr(module.SLMClient, "_fetch_all_agents", _fetch)
    monkeypatch.setattr(module.SLMClient, "_ws_listener", _listen)

    client = await module.init_slm_client("http://slm.example.test")

    assert seen == [client] and module.get_slm_client() is client
    await client.disconnect()


@pytest.mark.asyncio
async def test_shutdown_does_not_leave_a_build_that_stores_its_instance_afterwards():
    from dependency_container import AsyncServiceContainer

    started, release = asyncio.Event(), asyncio.Event()

    async def _hook(_service):
        started.set()
        await release.wait()

    container = AsyncServiceContainer()
    container.register_service("probe", object, factory=object)
    container._services["probe"].lifecycle_hooks["on_init"] = _hook
    build = asyncio.create_task(container.get_service("probe"))
    await asyncio.wait_for(started.wait(), timeout=10)

    shutdown = asyncio.create_task(container.shutdown_all_services())
    await asyncio.sleep(0)
    release.set()
    await asyncio.wait_for(asyncio.gather(build, shutdown), timeout=10)

    assert not container._instances and not container._initialized_services


@pytest.mark.asyncio
async def test_a_sync_service_is_not_kept_when_the_incremental_sync_cannot_be_set_up(monkeypatch):
    from services import knowledge_sync_service as module

    class _Sync:
        async def initialize(self):
            return False

    async def _no_optimizer(_service):
        return None

    monkeypatch.setattr(module, "IncrementalKnowledgeSync", _Sync)
    monkeypatch.setattr(module.KnowledgeSyncService, "_attach_rag_optimizer", _no_optimizer)
    module.get_sync_service.set_for_test(None)
    try:
        with pytest.raises(RuntimeError, match="setup failed"):
            await module.get_sync_service()
        assert module.get_sync_service.peek() is None
    finally:
        module.get_sync_service.set_for_test(None)


@pytest.mark.asyncio
async def test_an_unknown_external_provider_name_is_not_healthy(monkeypatch):
    from services.memory import external_provider_factory as module

    class _Config:
        external_memory_provider = "milvusx"

    monkeypatch.setattr(module, "config", _Config())
    monkeypatch.setattr(module.ExternalProviderFactory, "_name_unknown", False)

    assert await module.ExternalProviderFactory.health_check() is False


@pytest.mark.asyncio
async def test_a_rag_service_whose_setup_answers_false_is_not_kept(monkeypatch):
    from services import rag_service as module

    answers = [False, True]

    async def _initialize(_service):
        return answers.pop(0)

    monkeypatch.setattr(module.RAGService, "initialize", _initialize)
    await module.get_rag_service.reset()
    knowledge_base = MagicMock()

    with pytest.raises(RuntimeError, match="setup failed"):
        await module.get_rag_service(knowledge_base)
    assert module.get_rag_service.peek() is None

    service = await module.get_rag_service(knowledge_base)
    assert await module.get_rag_service(MagicMock()) is service  # the first knowledge base stays


@pytest.mark.asyncio
async def test_the_mesh_wiring_queues_a_rebuild_of_the_shared_rag_service():
    from initialization.neural_mesh_wiring import requeue_existing_rag_services
    from services.rag_service import get_rag_service

    service = SimpleNamespace(_mesh_retriever=None, _initialized=True)
    get_rag_service.set_for_test(service)

    requeue_existing_rag_services(SimpleNamespace(state=SimpleNamespace()))

    assert service._initialized is False
