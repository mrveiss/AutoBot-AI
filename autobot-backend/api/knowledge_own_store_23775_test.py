# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Explorer, graph sections and empty-collection cleanup with two local stores (#23775).

The real client factory, its cache and the async wrapper run; only the sync store under them is a fake,
because ``conftest.py`` stubs ``chromadb``. The same rule runs on real stores in
``repo_tests/knowledge_own_store_23775_test.py``.
"""

import uuid
from types import SimpleNamespace

import pytest
from chromadb.errors import NotFoundError
from fastapi import HTTPException

import knowledge_factory
import utils.async_chromadb_client as async_mod
import utils.chromadb_client as sync_mod
from api import knowledge_graph_sections as sections
from api.knowledge_chroma import get_collection_detail, list_collections, list_documents, search_collection
from api.knowledge_graph_sections import _built_buckets
from api.schemas_knowledge_chroma import ChromaSearchRequest
from api.schemas_knowledge_graph import GraphRequest
from knowledge import chroma_settings, own_store
from knowledge.backends.async_chromadb_adapter import AsyncChromaDBClient
from services import chroma_empty_collections as cleanup
from tests.fixtures.graph_buckets_fakes_20945 import ALICE, TENANT_A, manager, viewer

_MINE = {"user_id": ALICE, "tenant_id": TENANT_A}
_COMPANY = "company_tenant-a"
_REAL_OWN_NAMES = own_store.own_collection_names  # the fixture replaces it


class _Collection:
    def __init__(self, name, ids):
        self.name, self.ids, self.metadata = name, list(ids), {}
        self.id = uuid.uuid4()

    def count(self):
        return len(self.ids)

    def get(self, ids=None, include=None, limit=None, offset=None, **_):
        start = offset or 0
        rows = [i for i in self.ids if ids is None or i in ids][start : start + limit if limit else None]
        return {"ids": rows, "documents": [f"doc {i}" for i in rows], "metadatas": [dict(_MINE) for _ in rows]}


class _Store:
    def __init__(self, records):
        self.collections = {name: _Collection(name, ids) for name, ids in records.items()}

    def list_collections(self):
        return list(self.collections.values())

    def get_collection(self, name, embedding_function=None):
        if name not in self.collections:
            raise NotFoundError(f"Collection {name} does not exist")
        return self.collections[name]


class _Settings:
    """A config manager over flat dotted keys, read as ``chroma_settings`` reads one."""

    def __init__(self, values):
        self.values = values

    def get_nested(self, path, default=None):
        return self.values.get(path, default)


class _Running:
    """A running knowledge base that opened the path in force."""

    chromadb_collection = "autobot_memory"

    def __init__(self, settings):
        self._settings = settings

    @property
    def chromadb_path(self):
        return self._settings["memory.chromadb.path"]


@pytest.fixture
def stores(tmp_path, monkeypatch):
    """A default store and a configured one, told apart by path."""
    monkeypatch.chdir(tmp_path)
    own = tmp_path / "own"
    own.mkdir()
    (own / "chroma.sqlite3").touch()
    opened = {
        "data/chromadb": _Store({"autobot_memory": [], _COMPANY: ["c1"], "autobot_docs": ["live-doc"]}),
        str(own): _Store({"autobot_memory": ["m1", "m2", "m3"], "autobot_docs": []}),
    }
    for module in (async_mod, sync_mod):
        monkeypatch.setattr(module, "_CHROMADB_HOST", "")
    monkeypatch.setattr(async_mod, "_async_client_cache", {})
    monkeypatch.setattr(sync_mod, "get_chromadb_client", lambda path, *_a, **_k: opened[path])
    monkeypatch.setattr(own_store, "own_collection_names", lambda: {"autobot_memory"})
    configured = {"memory.chromadb.path": str(own)}
    for module in (own_store, sections):
        monkeypatch.setattr(module, "get_config_manager", lambda: _Settings(configured))
    running = _Running(configured)
    monkeypatch.setattr(knowledge_factory, "peek_knowledge_base", lambda: running)
    return SimpleNamespace(own=str(own), configured=configured, opened=opened)


async def _listed():
    return {c.name: c.count for c in (await list_collections(_=True)).data}


async def test_the_explorer_lists_the_main_collection_with_its_real_count(stores):
    assert (await _listed())["autobot_memory"] == 3
    assert (await get_collection_detail(name="autobot_memory", _=True)).data.count == 3


async def test_the_explorer_still_reaches_default_store_collections(stores):
    listed = await _listed()
    assert listed == {"autobot_docs": 1, "autobot_memory": 3, _COMPANY: 1}, "default wins for a name it writes"
    assert (await get_collection_detail(name=_COMPANY, _=True)).data.count == 1
    with pytest.raises(HTTPException) as missing:
        await get_collection_detail(name="absent", _=True)
    assert missing.value.status_code == 404


async def test_the_own_store_contributes_only_the_knowledge_base_collections(stores):
    """A stale copy in the configured directory must not bring back an archived or deleted collection."""
    stale = "company_tenant-archived"
    for name in (stale, "autobot_memory_optimized"):
        stores.opened[stores.own].collections[name] = _Collection(name, ["old"])
    assert set(await _listed()) == {"autobot_docs", "autobot_memory", _COMPANY}
    with pytest.raises(HTTPException) as missing:
        await get_collection_detail(name=stale, _=True)
    assert missing.value.status_code == 404


@pytest.mark.parametrize("broken", ["names", "store"])
async def test_an_unreadable_own_store_leaves_the_default_results_and_says_so(stores, monkeypatch, broken):
    def _fail():
        raise RuntimeError("redis down")

    if broken == "names":
        monkeypatch.setattr(own_store, "own_collection_names", _fail)
    else:
        del stores.opened[stores.own]  # opening it raises
    response = await list_collections(_=True)
    assert response.error == own_store.OWN_STORE_UNAVAILABLE
    assert {c.name for c in response.data} == {"autobot_docs", "autobot_memory", _COMPANY}
    assert (await get_collection_detail(name=_COMPANY, _=True)).error == own_store.OWN_STORE_UNAVAILABLE
    reads = (
        lambda: get_collection_detail(name="absent", _=True),
        lambda: list_documents(name="absent", request=None, limit=10, offset=0, _=True),
        lambda: search_collection(name="absent", request=ChromaSearchRequest(query="q"), http_request=None, _=True),
    )
    for read in reads:
        with pytest.raises(HTTPException) as unknown:
            await read()
        assert unknown.value.status_code == 503, "absence is unknown while a store is unreadable"


@pytest.mark.parametrize("path", ["data/chromadb", "./data/chromadb"])
async def test_the_default_path_is_one_store_listed_once(stores, path):
    stores.configured["memory.chromadb.path"] = path
    names = [c.name for c in (await list_collections(_=True)).data]
    assert names == ["autobot_memory", _COMPANY, "autobot_docs"], "the default client, unchanged"


async def test_a_configured_directory_with_no_store_is_not_opened(stores, tmp_path):
    stores.configured["memory.chromadb.path"] = str(tmp_path / "nothing-here")
    assert (await _listed())["autobot_memory"] == 0
    assert not (tmp_path / "nothing-here").exists()


async def test_the_graph_memory_section_reads_the_main_collection(stores):
    built = await _graph(stores, "autobot_memory")
    ids = {node["id"] for node in built["nodes"]}
    assert {f"bucket:autobot_memory:m{i}" for i in (1, 2, 3)} <= ids
    assert f"bucket:{_COMPANY}:c1" in ids, "company collections stay reachable"
    assert "bucket:autobot_docs:live-doc" in ids


async def _graph(stores, bound):
    default = AsyncChromaDBClient(await async_mod.get_async_chromadb_client())
    kb = SimpleNamespace(
        _async_chroma_client=default, chromadb_path=stores.own, chromadb_collection=bound, ownership_manager=manager()
    )
    return await _built_buckets(kb, GraphRequest(), viewer(admin=True))


async def test_the_graph_memory_section_holds_the_collection_bound_after_a_switch(stores):
    switched = "autobot_memory__model__abcd1234"
    stores.opened[stores.own].collections[switched] = _Collection(switched, ["s1"])
    built = await _graph(stores, switched)
    node = next(n for n in built["nodes"] if n["id"] == f"bucket:{switched}:s1")
    assert node["section"] == "memory" and switched not in built["unmapped"]


async def test_the_graph_marks_memory_failed_when_the_own_store_cannot_be_opened(stores):
    del stores.opened[stores.own]
    built = await _graph(stores, "autobot_memory")
    memory = next(s for s in built["sections"] if s["key"] == "memory")
    assert memory["failed"] and memory["total"] is None
    assert f"bucket:{_COMPANY}:c1" in {n["id"] for n in built["nodes"]}


async def test_cleanup_never_touches_the_default_copy_of_the_main_collection(stores):
    assert "autobot_memory" not in (await cleanup.scan_empty_collections()).empty
    done, reason = await cleanup.delete_empty_collection("autobot_memory")
    assert not done and "nothing deleted" in reason


async def test_the_running_knowledge_base_wins_over_a_setting_changed_since_it_started(stores, monkeypatch, tmp_path):
    running = SimpleNamespace(chromadb_path=stores.own)
    monkeypatch.setattr(knowledge_factory, "peek_knowledge_base", lambda: running)
    stores.configured["memory.chromadb.path"] = str(tmp_path / "changed-later")
    assert (await _listed())["autobot_memory"] == 3
    assert "autobot_memory" not in (await cleanup.scan_empty_collections()).empty


async def test_the_collection_the_running_knowledge_base_bound_is_one_of_its_own(stores, monkeypatch):
    """A name changed since it started: the explorer and the cleanup check still treat the bound one as its own."""
    bound = "bound_before_the_setting_changed"
    stores.opened["data/chromadb"].collections[bound] = _Collection(bound, [])
    stores.opened[stores.own].collections[bound] = _Collection(bound, ["b1", "b2"])
    running = SimpleNamespace(chromadb_path=stores.own, chromadb_collection=bound)
    monkeypatch.setattr(knowledge_factory, "peek_knowledge_base", lambda: running)
    monkeypatch.setattr(own_store, "own_collection_names", _REAL_OWN_NAMES)
    monkeypatch.setattr("services.kb_wipe_chroma.kb_collection_names", lambda: ["autobot_memory"])
    assert (await _listed())[bound] == 2
    assert bound in await own_store.names_shadowed_in_default(stores.own)
    done, reason = await cleanup.delete_empty_collection(bound)
    assert not done and "nothing deleted" in reason


async def test_with_no_running_knowledge_base_a_separate_store_is_not_shown(stores, monkeypatch):
    """A refused start leaves the live vectors in the default store; the configured one may hold a copy."""
    monkeypatch.setattr(knowledge_factory, "peek_knowledge_base", lambda: None)
    response = await list_collections(_=True)
    assert response.error == own_store.OWN_STORE_UNAVAILABLE
    assert {c.name: c.count for c in response.data} == {"autobot_docs": 1, "autobot_memory": 0, _COMPANY: 1}
    detail = await get_collection_detail(name="autobot_memory", _=True)
    assert detail.data.count == 0 and detail.error == own_store.OWN_STORE_UNAVAILABLE
    assert "autobot_memory" not in (await cleanup.scan_empty_collections()).empty, "cleanup stays as careful"


def test_the_path_is_the_one_the_knowledge_base_opens(tmp_path, monkeypatch):
    """Fails when the two stop reading the setting the same way."""
    from knowledge import base

    nested = {"memory": {"chromadb": {"path": str(tmp_path)}}}

    class _Manager:
        def get(self, key, default=None):
            return nested.get(key, default)

        def get_nested(self, path, default=None):
            current = nested
            for key in path.split("."):
                if not isinstance(current, dict) or key not in current:
                    return default
                current = current[key]
            return current

    monkeypatch.setattr(own_store, "get_config_manager", _Manager)
    monkeypatch.setattr(chroma_settings, "_started_with", None)  # starting a KB records its settings (#23767)
    monkeypatch.setattr(knowledge_factory, "peek_knowledge_base", lambda: None)
    monkeypatch.setattr(base, "initial_collection", lambda _kb, configured: configured)
    kb = SimpleNamespace(config_manager=_Manager())
    base.KnowledgeBaseCore._init_chromadb_config(kb)
    assert own_store.own_store_path() == kb.chromadb_path
