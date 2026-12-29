# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24249, #24293: a delete that names what was checked keeps a fact that was replaced since then."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import fakeredis
import pytest

import knowledge.fact_delete as delete_mod
from autobot_shared.content_digest import fact_dedup_key
from knowledge.fact_delete import FactDeleteMixin
from knowledge.fact_projection import FactProjectionMixin
from knowledge.facts import FactsMixin
from models.knowledge_fact import KnowledgeFact
from testkit.fake_async_session import FakeAsyncSession

_CHECKED = {"content": "old", "metadata": {"source_type": "connector"}, "content_hash": "h1"}


class _KB(FactDeleteMixin):
    """The real delete and read over a fake Redis, with a list for the vector store."""

    _read_fact_for_write = FactProjectionMixin._read_fact_for_write
    _decode_fact_data = FactsMixin._decode_fact_data

    def __init__(self) -> None:
        self.vectors, self.redis_client = ["f1"], fakeredis.FakeRedis()
        self.redis_client.hset("fact:f1", mapping={"content": "old", "metadata": "{}", "timestamp": "t1"})
        self.redis_client.set("content_hash:%s" % fact_dedup_key("old"), "f1")
        self.ensure_initialized = self._schedule_bm25_refresh = MagicMock()
        self._decrement_stat = self._increment_stat = AsyncMock()
        self._durable_delete = AsyncMock()  # the checked delete removes no row by id alone

    async def _delete_fact_from_vector_store(self, fact_id: str) -> None:
        self.vectors.remove(fact_id)

    def redis(self) -> MagicMock:
        return self.redis_client


@pytest.fixture
def stored(monkeypatch) -> FakeAsyncSession:
    row = KnowledgeFact(id="f1", content="old", metadata_json={"source_type": "connector"}, content_hash="h1")
    session = FakeAsyncSession(rows={(KnowledgeFact, "f1"): row})
    monkeypatch.setattr("knowledge.fact_store.get_async_session_factory", lambda: lambda: session)
    monkeypatch.setattr("knowledge.fact_store._note_for_embedding_switch", AsyncMock())
    monkeypatch.setattr(delete_mod, "unindex_deleted_fact", AsyncMock())
    monkeypatch.setattr(delete_mod, "invalidate_fact_rows", MagicMock())
    return session


async def test_the_fact_that_was_checked_is_deleted(stored) -> None:
    kb = _KB()

    assert (await kb.delete_fact_if_unchanged("f1", _CHECKED))["status"] == "success"
    assert (kb.vectors, stored.rows) == ([], {})


@pytest.mark.parametrize(
    "column, value",
    [("content", "new"), ("content_hash", "h2"), ("metadata_json", {"source_type": "connector", "pinned": True})],
)
async def test_a_fact_that_was_replaced_stays(stored, column, value) -> None:
    kb = _KB()
    setattr(stored.rows[(KnowledgeFact, "f1")], column, value)

    assert (await kb.delete_fact_if_unchanged("f1", _CHECKED))["status"] == "changed"
    assert kb.vectors == ["f1"] and list(stored.rows) == [(KnowledgeFact, "f1")]
    kb._durable_delete.assert_not_awaited()


async def test_a_row_written_for_a_fact_that_had_none_is_kept(stored) -> None:
    kb = _KB()

    assert (await kb.delete_fact_if_unchanged("f1", None))["status"] == "changed"
    assert list(stored.rows) == [(KnowledgeFact, "f1")]


async def test_a_failed_vector_delete_keeps_the_row(stored) -> None:
    kb = _KB()
    kb.vectors = []  # removing from it raises

    assert (await kb.delete_fact_if_unchanged("f1", _CHECKED))["status"] == "error"
    assert list(stored.rows) == [(KnowledgeFact, "f1")]


def _store_again_after_the_row_delete(stored, kb, monkeypatch, content: str, with_row: bool = True) -> None:
    """A write under the same id, in the gap between the row delete and the clean-up of the projections."""

    async def _write(fact_id: str) -> None:
        if with_row:
            stored.rows[(KnowledgeFact, fact_id)] = KnowledgeFact(id=fact_id, content=content, metadata_json={})
        kb.redis_client.hset("fact:f1", mapping={"content": content, "metadata": "{}", "timestamp": "t2"})
        kb.redis_client.set("content_hash:%s" % fact_dedup_key(content), fact_id)
        kb.vectors.append(fact_id)

    monkeypatch.setattr("knowledge.fact_store._note_for_embedding_switch", _write)


@pytest.mark.parametrize("content", ["clean", "old"])
async def test_a_fact_stored_again_before_the_clean_up_keeps_all_it_owns(stored, monkeypatch, content) -> None:
    kb = _KB()
    _store_again_after_the_row_delete(stored, kb, monkeypatch, content)

    assert (await kb.delete_fact_if_unchanged("f1", _CHECKED))["status"] == "success"
    assert stored.rows[(KnowledgeFact, "f1")].content == content
    assert kb.redis_client.hget("fact:f1", "content") == content.encode()
    assert kb.redis_client.get("content_hash:%s" % fact_dedup_key(content)) == b"f1"
    assert kb.vectors == ["f1"]
    kb._durable_delete.assert_not_awaited()
    kb._decrement_stat.assert_not_awaited()
    assert bool(kb.redis_client.exists("content_hash:%s" % fact_dedup_key("old"))) == (content == "old")


async def test_a_hash_rewritten_with_no_row_is_taken_with_its_text(stored, monkeypatch) -> None:
    kb = _KB()
    _store_again_after_the_row_delete(stored, kb, monkeypatch, "rewritten", with_row=False)

    assert (await kb.delete_fact_if_unchanged("f1", _CHECKED))["status"] == "success"
    assert not kb.redis_client.exists("fact:f1")


async def test_a_row_that_arrives_between_the_two_looks_keeps_its_hash(stored, monkeypatch) -> None:
    kb = _KB()
    _store_again_after_the_row_delete(stored, kb, monkeypatch, "clean", with_row=False)
    newer = {"content": "clean", "metadata": {}, "content_hash": "h3"}
    monkeypatch.setattr("knowledge.fact_store.load_fact", AsyncMock(side_effect=[None, newer]))

    assert (await kb.delete_fact_if_unchanged("f1", _CHECKED))["status"] == "success"
    assert kb.redis_client.hget("fact:f1", "content") == b"clean"


async def test_a_delete_that_nothing_overtook_cleans_the_projections(stored) -> None:
    kb = _KB()

    assert (await kb.delete_fact_if_unchanged("f1", _CHECKED))["status"] == "success"
    assert not kb.redis_client.exists("fact:f1", "content_hash:%s" % fact_dedup_key("old"))
    assert kb._decrement_stat.await_count == 2
