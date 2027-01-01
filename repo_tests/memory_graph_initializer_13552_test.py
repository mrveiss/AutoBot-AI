# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What init_memory_graph_redis seeds, the running backend reads (#13552)."""

import importlib.util
import sys
from pathlib import Path

import pytest
import redis

from autobot_memory_graph import UNSCOPED_ALL_USERS, AutoBotMemoryGraph, OwnerScope
from autobot_memory_graph.core import ENTITY_TYPES
from autobot_memory_graph.held_writes import HELD_CONDITION

SCRIPT = (
    Path(__file__).resolve().parents[1] / "autobot-infrastructure/shared/scripts/utilities/init_memory_graph_redis.py"
)


def _load_script():
    spec = importlib.util.spec_from_file_location("init_memory_graph_redis_13552", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class _Json:
    def __init__(self, docs):
        self._docs = docs

    async def get(self, key):
        return self._docs.get(key)

    async def set(self, key, path, doc):
        self._docs[key] = doc

    async def arrappend(self, key, path, item):
        self._docs[key][path.removeprefix("$.")].append(item)


class FakeAsyncRedis:
    """The JSON and FT.* calls the runtime graph makes, over plain dicts."""

    def __init__(self):
        self.docs, self.indexes = {}, {}

    async def aclose(self):
        pass

    async def exists(self, key):
        return int(key in self.docs)

    async def execute_command(self, command, name, *args):
        if command == "FT.CREATE":
            self.indexes[name] = args[args.index("PREFIX") + 2]
        elif command == "FT.INFO" and name not in self.indexes:
            raise RuntimeError("Unknown index name")
        return ["index_name", name]

    def json(self):
        return _Json(self.docs)


class _SyncIndex:
    def __init__(self, indexes, name):
        self._indexes, self._name = indexes, name

    def info(self):
        if self._name not in self._indexes:
            raise redis.ResponseError("Unknown index name")
        return []

    def dropindex(self, delete_documents=False):
        assert delete_documents is False
        del self._indexes[self._name]


class FakeSyncRedis:
    def __init__(self, indexes):
        self._indexes = indexes

    def ft(self, name):
        return _SyncIndex(self._indexes, name)

    def close(self):
        pass


@pytest.fixture
def setup(monkeypatch):
    backend = FakeAsyncRedis()

    async def _client(**_kwargs):
        return backend

    monkeypatch.setattr("autobot_memory_graph.core.get_async_redis_client", _client)
    initializer = _load_script().MemoryGraphInitializer()
    initializer.redis_client = FakeSyncRedis(backend.indexes)
    yield initializer, backend
    initializer.cleanup()


def _runtime_graph(backend):
    graph = AutoBotMemoryGraph()
    graph._initialized = True
    graph.redis_client = backend
    graph.knowledge_base = None
    return graph


def _seed_input(initializer, tmp_path):
    entities = []
    for session in ("aaaaaaaa-1", "bbbbbbbb-2"):
        transcript = tmp_path / f"{session}.json"
        transcript.write_text('{"messages": [{"user": "DECISION: use redis"}]}', encoding="utf-8")
        entities.append(initializer._conversation_to_entity(transcript))
    return entities, initializer._extract_conversation_relations(entities)


def test_the_indexes_are_the_ones_the_backend_creates(setup):
    initializer, backend = setup

    assert initializer.create_indexes() is True

    assert backend.indexes == {"memory_entity_idx": "memory:entity:", "memory_fulltext_idx": "memory:entity:"}


def test_rollback_leaves_an_index_the_run_did_not_create(setup):
    initializer, backend = setup
    backend.indexes["memory_entity_idx"] = "memory:entity:"

    initializer.create_indexes()
    initializer.rollback()

    assert list(backend.indexes) == ["memory_entity_idx"]


def test_the_runtime_reads_back_what_the_script_seeded(setup, tmp_path):
    initializer, backend = setup
    entities, relations = _seed_input(initializer, tmp_path)

    stats = initializer._write_entities_and_relations(entities, relations)

    assert stats == {"status": "success", "entities_created": 2, "relations_created": 2}
    read = initializer._runner.run(
        _runtime_graph(backend).get_entity(entity_id="aaaaaaaa-1", include_relations=True, owner=UNSCOPED_ALL_USERS)
    )
    assert read["type"] in ENTITY_TYPES
    assert [r["to"] for r in read["relations"]["outgoing"]] == ["bbbbbbbb-2"]
    assert [r["from"] for r in read["relations"]["incoming"]] == ["bbbbbbbb-2"]


def test_a_seeded_transcript_is_not_visible_to_a_user(setup, tmp_path):
    initializer, backend = setup
    entities, relations = _seed_input(initializer, tmp_path)
    initializer._write_entities_and_relations(entities, relations)

    read = initializer._runner.run(
        _runtime_graph(backend).get_entity(entity_id="aaaaaaaa-1", owner=OwnerScope.for_user("user-a"))
    )

    assert read is None


def test_a_second_run_rewrites_nothing_and_adds_no_duplicate(setup, tmp_path):
    initializer, backend = setup
    entities, relations = _seed_input(initializer, tmp_path)
    initializer._write_entities_and_relations(entities, relations)
    backend.docs["memory:entity:aaaaaaaa-1"]["observations"].append("added by the backend")

    stats = initializer._write_entities_and_relations(entities, relations)

    assert (stats["entities_created"], stats["relations_created"]) == (0, 0)
    assert "added by the backend" in backend.docs["memory:entity:aaaaaaaa-1"]["observations"]
    assert len(backend.docs["memory:relations:out:aaaaaaaa-1"]["relations"]) == 1


def test_migrate_writes_nothing_says_why_and_exits_non_zero(setup, monkeypatch, caplog):
    initializer, backend = setup
    module = sys.modules[type(initializer).__module__]
    benchmarked = []
    with monkeypatch.context() as patched:
        patched.setattr(sys, "argv", ["init", "--migrate", "--benchmark"])
        patched.setattr(module, "MemoryGraphInitializer", lambda: initializer)
        patched.setattr(initializer, "connect", lambda: True)
        patched.setattr(initializer, "cleanup", lambda: None)
        patched.setattr(initializer, "benchmark_performance", lambda: benchmarked.append(True) or {})

        with pytest.raises(SystemExit) as ended:
            module.main()

    assert ended.value.code == 1
    assert benchmarked == [True]
    assert backend.docs == {}
    assert "#13840" in caplog.text and HELD_CONDITION in caplog.text
