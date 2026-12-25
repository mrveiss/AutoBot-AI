# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One view over two REAL local ChromaDB stores (#23775).

It lives under ``repo_tests/`` because ``autobot-backend/conftest.py`` replaces ``chromadb`` with a stub.
"""

from __future__ import annotations

import pytest

import utils.async_chromadb_client as async_mod
import utils.chromadb_client as sync_mod
from knowledge import own_store

chromadb = pytest.importorskip("chromadb")
if not list(getattr(chromadb, "__path__", []) or []):
    pytest.skip("chromadb is stubbed, not the real library", allow_module_level=True)

_COMPANY = "company_tenant-a"


def _seed(path, records) -> None:
    from chromadb.config import Settings

    client = chromadb.PersistentClient(path=str(path), settings=Settings(anonymized_telemetry=False, allow_reset=False))
    for name, size in records.items():
        collection = client.create_collection(name, embedding_function=None)
        if size:
            collection.add(ids=[str(i) for i in range(size)], embeddings=[[0.1, 0.2]] * size)


@pytest.fixture
def two_stores(tmp_path, monkeypatch):
    from chromadb.api.client import SharedSystemClient

    SharedSystemClient.clear_system_cache()  # the default path is relative: never reuse another test's store
    monkeypatch.chdir(tmp_path)
    for module in (async_mod, sync_mod):
        monkeypatch.setattr(module, "_CHROMADB_HOST", "")
    monkeypatch.setattr(async_mod, "_async_client_cache", {})
    monkeypatch.setattr(sync_mod, "_sync_client_cache", {})
    monkeypatch.setattr(own_store, "own_collection_names", lambda: {"autobot_memory"})
    _seed("data/chromadb", {"autobot_memory": 1, _COMPANY: 2, "autobot_docs": 2})
    _seed(tmp_path / "own", {"autobot_memory": 3, "autobot_docs": 1, "company_tenant-archived": 1})
    yield str(tmp_path / "own")
    SharedSystemClient.clear_system_cache()


async def _view(path):
    return await own_store.with_own_store(await async_mod.get_async_chromadb_client(), path)


async def test_the_own_store_adds_only_the_knowledge_base_collections(two_stores):
    view = await _view(two_stores)
    names = await view.list_collections()
    counts = {name: await (await view.get_collection(name)).count() for name in names}
    assert counts == {"autobot_docs": 2, "autobot_memory": 3, _COMPANY: 2}


async def test_the_default_copy_of_the_main_collection_is_the_shadowed_one(two_stores):
    assert await own_store.names_shadowed_in_default(two_stores) == {"autobot_memory"}


async def test_reading_creates_no_store_and_no_collection(two_stores, tmp_path):
    default = await async_mod.get_async_chromadb_client()
    assert await own_store.with_own_store(default, str(tmp_path / "absent")) is default
    assert not (tmp_path / "absent").exists()
    with pytest.raises(Exception, match="does not exist|not found"):
        await (await _view(two_stores)).get_collection("never_made")
    assert "never_made" not in await (await _view(two_stores)).list_collections()
