# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The ``memory.chromadb`` settings take effect, and a new path never hides existing vectors (#23767)."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

from config.loader import apply_env_overrides
from knowledge import chroma_settings
from services import kb_wipe_action, kb_wipe_chroma, kb_wipe_request


def _manager_over(values):
    """A manager that reads *values* on every call, so a test can change a setting while it runs."""
    return SimpleNamespace(get_nested=lambda path, default=None: values.get(path.rsplit(".", 1)[-1], default))


def _manager(**values):
    return _manager_over(values)


@pytest.fixture
def default_store(tmp_path, monkeypatch):
    """A default store under a temporary working directory; the returned dict is its ``{collection: vectors}``."""
    monkeypatch.chdir(tmp_path)
    store = tmp_path / chroma_settings.DEFAULT_PATH
    store.mkdir(parents=True)
    (store / "chroma.sqlite3").touch()
    monkeypatch.setattr("utils.chromadb_client._CHROMADB_HOST", "")
    vectors: dict[str, int] = {}

    async def get(name):
        return SimpleNamespace(count=AsyncMock(return_value=vectors[name])) if name in vectors else None

    opened = AsyncMock(return_value=SimpleNamespace(get_collection_or_none=get))
    monkeypatch.setattr("knowledge.backends.get_async_default_client", opened)
    return SimpleNamespace(vectors=vectors, opened=opened, path=store)


def test_configured_values_are_used_and_numbers_are_numbers():
    manager = _manager(path="/srv/kb", collection_name="mine", space="l2", construction_ef="200", search_ef=50, M="16")
    assert chroma_settings.configured_path(manager) == "/srv/kb"
    assert chroma_settings.configured_collection(manager) == "mine"
    assert chroma_settings.hnsw_settings(manager) == ("l2", 200, 50, 16)


@pytest.mark.parametrize("manager", [_manager(), _manager(path="", collection_name=None, M=None)])
def test_unset_or_blank_means_the_defaults(manager):
    assert chroma_settings.configured_path(manager) == "data/chromadb"
    assert chroma_settings.configured_collection(manager) == "autobot_memory"
    assert chroma_settings.hnsw_settings(manager) == ("cosine", 300, 100, 32)


@pytest.mark.asyncio
@pytest.mark.parametrize("held", ["autobot_memory", "mine", "space_b"])
async def test_a_new_path_is_refused_while_the_default_store_holds_vectors(default_store, held):
    default_store.vectors[held] = 7
    with pytest.raises(chroma_settings.VectorsWouldBeHidden, match=rf"{held} \(7 vectors\)"):
        await chroma_settings.refuse_if_default_store_holds_data("elsewhere", ["space_b", "mine"])


@pytest.mark.asyncio
async def test_a_new_path_is_accepted_when_only_other_features_use_the_default_store(default_store):
    default_store.vectors.update({"autobot_memory": 0, "autobot_docs": 40})
    await chroma_settings.refuse_if_default_store_holds_data("elsewhere", ["autobot_memory"])


@pytest.mark.asyncio
async def test_the_default_path_in_any_spelling_is_never_refused(default_store):
    default_store.vectors["autobot_memory"] = 7
    for path in ("data/chromadb", "./data/chromadb", str(default_store.path)):
        await chroma_settings.refuse_if_default_store_holds_data(path, [])
    default_store.opened.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_missing_default_store_is_not_created(default_store):
    (default_store.path / "chroma.sqlite3").unlink()
    await chroma_settings.refuse_if_default_store_holds_data("elsewhere", [])
    default_store.opened.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_chromadb_server_ignores_the_path(default_store, monkeypatch):
    monkeypatch.setattr("utils.chromadb_client._CHROMADB_HOST", "chroma.example")
    default_store.vectors["autobot_memory"] = 7
    await chroma_settings.refuse_if_default_store_holds_data("elsewhere", [])
    default_store.opened.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_unreadable_default_store_is_refused(default_store):
    default_store.opened.side_effect = ConnectionError("unreadable")
    with pytest.raises(ConnectionError):
        await chroma_settings.refuse_if_default_store_holds_data("elsewhere", [])


@pytest.mark.asyncio
async def test_a_name_that_does_not_exist_is_refused_while_the_default_collection_holds_vectors(default_store):
    default_store.vectors["autobot_memory"] = 7
    with pytest.raises(chroma_settings.VectorsWouldBeHidden, match="'typo', which does not exist"):
        await chroma_settings.refuse_if_vectors_would_be_hidden("data/chromadb", "typo", "typo")


@pytest.mark.asyncio
@pytest.mark.parametrize(("count", "warned"), [(0, True), (5, True), (7, False)])
async def test_an_existing_name_opens_and_warns_when_it_holds_fewer(default_store, monkeypatch, count, warned):
    warning = Mock()
    monkeypatch.setattr(chroma_settings.logger, "warning", warning)
    default_store.vectors.update({"autobot_memory": 7, "migrated": count})
    await chroma_settings.refuse_if_vectors_would_be_hidden("data/chromadb", "migrated", "migrated")
    assert warning.called is warned


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("vectors", "configured", "bound"),
    [
        ({}, "fresh", "fresh"),  # a new installation with its own name
        ({"autobot_memory": 7}, "typo", "space_b"),  # a switched embedding space wins over the configured name
        ({"autobot_memory": 7}, "autobot_memory", "autobot_memory"),
    ],
)
async def test_a_name_that_hides_nothing_is_accepted(default_store, vectors, configured, bound):
    default_store.vectors.update(vectors)
    await chroma_settings.refuse_if_vectors_would_be_hidden("data/chromadb", configured, bound)


@pytest.fixture
def wipe(default_store, monkeypatch):
    """The real wipe planning over ``default_store``; ``settings`` are the ``memory.chromadb`` values in force."""
    settings: dict[str, str] = {}
    monkeypatch.setattr("config.manager.get_config_manager", lambda: _manager(**settings))
    monkeypatch.setattr(kb_wipe_chroma, "read_embedding_space_strict", lambda: None)
    monkeypatch.setattr(kb_wipe_action, "plan_redis", lambda *_a, **_k: [])
    planned_at = datetime(2026, 11, 8, 8, 0, tzinfo=timezone.utc)
    monkeypatch.setattr("knowledge.fact_store.database_now", AsyncMock(return_value=planned_at))
    monkeypatch.setattr("knowledge.fact_store.count_facts_through", AsyncMock(return_value=0))
    return settings


@pytest.mark.asyncio
async def test_the_wipe_uses_the_configured_store_and_collection(default_store, wipe):
    wipe.update(path="elsewhere", collection_name="mine")
    default_store.vectors["mine"] = 0
    plan = await kb_wipe_action.plan_kb_wipe()
    assert [item["name"] for item in plan["chroma_collections"]] == ["mine"]
    assert default_store.opened.await_args.kwargs == {"db_path": "elsewhere"}


@pytest.mark.asyncio
@pytest.mark.parametrize("settings", [{"path": "elsewhere"}, {"collection_name": "typo"}])
async def test_a_wipe_is_refused_where_the_knowledge_base_would_not_start(default_store, wipe, settings):
    """Both when it is planned and, for an approved plan, before anything is deleted."""
    wipe.update(settings)
    default_store.vectors["autobot_memory"] = 7
    plan = {"fact_rows": 0, "fact_rows_through": "2026-11-08T08:00:00+00:00", "databases": [], "chroma_collections": []}
    approval = SimpleNamespace(id="a-1", context={"plan": plan})
    with pytest.raises(chroma_settings.VectorsWouldBeHidden):
        await kb_wipe_action.plan_kb_wipe()
    with pytest.raises(chroma_settings.VectorsWouldBeHidden):
        await kb_wipe_action._frozen_scope(approval)


@pytest.mark.asyncio
async def test_a_wipe_is_refused_after_a_settings_change_until_a_restart(default_store, wipe, monkeypatch):
    """The running knowledge base keeps the store it opened, even when the default store is empty."""
    manager = _manager_over(wipe)
    monkeypatch.setattr("config.manager.get_config_manager", lambda: manager)
    monkeypatch.setattr(chroma_settings, "_started_with", None)
    wipe.update(path="store_a")
    assert chroma_settings.settings_for_start(manager) == ("store_a", "autobot_memory")
    await kb_wipe_action.plan_kb_wipe()

    wipe.update(path="store_b")
    with pytest.raises(chroma_settings.VectorsWouldBeHidden, match="Restart the backend"):
        await kb_wipe_action.plan_kb_wipe()

    chroma_settings.settings_for_start(manager)
    await kb_wipe_action.plan_kb_wipe()


def test_the_environment_wins_over_the_config_files(monkeypatch):
    """The index migration tells an operator to set AUTOBOT_CHROMADB_COLLECTION; the shipped file names one too."""
    monkeypatch.setenv("AUTOBOT_CHROMADB_COLLECTION", "migrated")
    monkeypatch.setenv("AUTOBOT_HNSW_M", "16")
    from_files = {"memory": {"chromadb": {"path": "data/chromadb", "collection_name": "autobot_memory"}}}
    chromadb = apply_env_overrides(from_files)["memory"]["chromadb"]
    assert (chromadb["path"], chromadb["collection_name"], chromadb["hnsw"]) == ("data/chromadb", "migrated", {"M": 16})


@pytest.mark.asyncio
async def test_a_refused_wipe_answers_409_and_logs_the_details(default_store, wipe, monkeypatch):
    """The client learns which settings to check; the exception's own text goes only to the log (#17601)."""
    wipe.update(collection_name="typo")
    default_store.vectors["autobot_memory"] = 7
    log = Mock()
    monkeypatch.setattr(kb_wipe_request, "logger", log)
    with pytest.raises(HTTPException) as refused:
        await kb_wipe_request.planned_kb_wipe()
    assert refused.value.status_code == 409
    assert "memory.chromadb.collection_name" in refused.value.detail
    assert "typo" not in refused.value.detail
    assert "'typo', which does not exist" in str(log.warning.call_args.args[1])


@pytest.mark.asyncio
async def test_a_wipe_after_a_switched_embedding_space_ignores_a_configured_name_that_is_missing(
    default_store, wipe, monkeypatch
):
    """The knowledge base opens the switched space's collection, so the configured name hides nothing."""
    monkeypatch.setattr(kb_wipe_chroma, "read_embedding_space_strict", lambda: SimpleNamespace(collection="space_b"))
    wipe.update(collection_name="typo")
    default_store.vectors.update({"autobot_memory": 7, "space_b": 9})
    plan = await kb_wipe_action.plan_kb_wipe()
    assert "space_b" in [item["name"] for item in plan["chroma_collections"]]
