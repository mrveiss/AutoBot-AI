# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24249, #24293: a delete that names what was checked keeps a fact that was replaced since then.

#24389: the delete by id alone leaves the same to a fact stored again meanwhile. #24402: a mapping another fact took
over stays.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import fakeredis
import fakeredis.aioredis
import pytest

import knowledge.fact_delete as delete_mod
from autobot_shared.content_digest import fact_dedup_key
from autobot_shared.eventually import eventually
from autobot_shared.fact_key_families import FACT_ORIGIN_SESSION_PREFIX
from background_vectorization import PENDING_SET_KEY
from knowledge import category_quarantine as cq
from knowledge import fact_store
from knowledge.fact_delete import FactDeleteMixin
from knowledge.fact_projection import FactProjectionMixin
from knowledge.facts import FactsMixin
from knowledge.ownership import KnowledgeOwnership
from models.knowledge_fact import KnowledgeFact
from testkit.fake_async_session import FakeAsyncSession, FakeResult

_CHECKED = {"content": "old", "metadata": {"source_type": "connector"}, "content_hash": "h1"}


class _KB(FactDeleteMixin):
    """The real delete and read over a fake Redis, with a list for the vector store."""

    _read_fact_for_write = FactProjectionMixin._read_fact_for_write
    _decode_fact_data = FactsMixin._decode_fact_data
    _project_fact_to_redis = FactsMixin._project_fact_to_redis
    _track_session_fact_relationship = FactsMixin._track_session_fact_relationship

    def __init__(self) -> None:
        self.server = fakeredis.FakeServer()
        self.vectors, self.redis_client = ["f1"], fakeredis.FakeRedis(server=self.server)
        self.redis_client.hset("fact:f1", mapping={"content": "old", "metadata": "{}", "timestamp": "t1"})
        self.redis_client.set("content_hash:%s" % fact_dedup_key("old"), "f1")
        self.ensure_initialized = self._schedule_bm25_refresh = MagicMock()
        self._decrement_stat = self._increment_stat = AsyncMock()

    async def _delete_fact_from_vector_store(self, fact_id: str) -> None:
        self.vectors.remove(fact_id)

    def redis(self) -> MagicMock:
        return self.redis_client


@pytest.fixture
def stored(monkeypatch) -> FakeAsyncSession:
    row = KnowledgeFact(id="f1", content="old", metadata_json={"source_type": "connector"}, content_hash="h1")

    def _remove(statement) -> FakeResult:
        """The row delete by id: the fake session runs no SQL, so it is done here, with the count of rows."""
        assert statement.is_delete
        return FakeResult(rowcount=int(session.rows.pop((KnowledgeFact, "f1"), None) is not None))

    session = FakeAsyncSession(rows={(KnowledgeFact, "f1"): row}, default_result=_remove)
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


async def test_a_row_written_for_a_fact_that_had_none_is_kept(stored) -> None:
    kb = _KB()

    assert (await kb.delete_fact_if_unchanged("f1", None))["status"] == "changed"
    assert list(stored.rows) == [(KnowledgeFact, "f1")]


async def test_a_failed_vector_delete_keeps_the_row(stored) -> None:
    kb = _KB()
    kb.vectors = []  # removing from it raises

    assert (await kb.delete_fact_if_unchanged("f1", _CHECKED))["status"] == "error"
    assert list(stored.rows) == [(KnowledgeFact, "f1")]


async def _deleted(kb, by: str) -> dict:
    """The delete by id alone (#24389), or the one that names what was checked (#24249)."""
    if by == "by-id":
        return await kb.delete_fact("f1")
    return await kb.delete_fact_if_unchanged("f1", _CHECKED)


_BOTH_DELETES = pytest.mark.parametrize("by", ["checked", "by-id"])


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
@_BOTH_DELETES
async def test_a_fact_stored_again_before_the_clean_up_keeps_all_it_owns(stored, monkeypatch, content, by) -> None:
    kb = _KB()
    _store_again_after_the_row_delete(stored, kb, monkeypatch, content)

    assert (await _deleted(kb, by))["status"] == "success"
    assert stored.rows[(KnowledgeFact, "f1")].content == content
    assert kb.redis_client.hget("fact:f1", "content") == content.encode()
    assert kb.redis_client.get("content_hash:%s" % fact_dedup_key(content)) == b"f1"
    assert kb.vectors == ["f1"]
    assert kb._decrement_stat.await_count == 2, "the removed row gives up its count (#24338)"
    assert bool(kb.redis_client.exists("content_hash:%s" % fact_dedup_key("old"))) == (content == "old")


@_BOTH_DELETES
async def test_a_hash_rewritten_with_no_row_is_taken_with_its_text(stored, monkeypatch, by) -> None:
    kb = _KB()
    _store_again_after_the_row_delete(stored, kb, monkeypatch, "rewritten", with_row=False)

    assert (await _deleted(kb, by))["status"] == "success"
    assert not kb.redis_client.exists("fact:f1")


async def test_a_row_that_arrives_between_the_two_looks_keeps_its_hash(stored, monkeypatch) -> None:
    kb = _KB()
    _store_again_after_the_row_delete(stored, kb, monkeypatch, "clean", with_row=False)
    newer = {"content": "clean", "metadata": {}, "content_hash": "h3"}
    monkeypatch.setattr("knowledge.fact_store.load_fact", AsyncMock(side_effect=[None, newer]))

    assert (await kb.delete_fact_if_unchanged("f1", _CHECKED))["status"] == "success"
    assert kb.redis_client.hget("fact:f1", "content") == b"clean"


async def _written_again(kb, stored, content: str = "old", **metadata) -> None:
    """A whole write under the id: the row first, then each projection, and the category that is given to it."""
    row = KnowledgeFact(id="f1", content=content, metadata_json={"source_session_id": "s1", **metadata})
    stored.rows[(KnowledgeFact, "f1")] = row
    await kb._project_fact_to_redis("f1", content, row.metadata_json)
    kb.redis_client.sadd(PENDING_SET_KEY, "f1")


_TAKEN_AWAY = [
    "content_hash:%s" % fact_dedup_key("old"),
    "%sf1" % FACT_ORIGIN_SESSION_PREFIX,
    "unique_key:man_page:k",
]


@pytest.mark.parametrize("before_the_drop", [True, False], ids=["before", "contrast-after"])
@_BOTH_DELETES
async def test_a_fact_stored_again_during_the_clean_up_ends_with_all_its_projections(
    stored, before_the_drop, by
) -> None:
    """#24249: the write comes once the old hash is taken. After the drop it loses nothing, which was so before."""
    kb = _KB()
    kb.redis_client.hset("fact:f1", "metadata", '{"unique_key": "k"}')
    drop = kb._cleanup_fact_mappings

    async def _overtaken(*args) -> None:
        if before_the_drop:
            await _written_again(kb, stored, unique_key="k")
        await drop(*args)
        if not before_the_drop:
            await _written_again(kb, stored, unique_key="k")

    kb._cleanup_fact_mappings = _overtaken

    assert (await _deleted(kb, by))["status"] == "success"
    assert [kb.redis_client.exists(key) for key in _TAKEN_AWAY] == [1, 1, 1]
    assert kb.redis_client.sismember(PENDING_SET_KEY, "f1"), "the vector may have gone with the old one"
    assert kb.redis_client.hget("fact:f1", "content") == b"old"


@_BOTH_DELETES
async def test_a_fact_stored_again_during_the_clean_up_keeps_its_owner_and_its_category(
    stored, monkeypatch, by
) -> None:
    """#24249: both are named by the old fact and by the new one, so the clean-up takes away what the write just set."""
    kb, owned = _KB(), {"owner_id": "u1", "organization_id": "o1"}
    kb.ownership_manager = KnowledgeOwnership(kb.redis_client)
    redis = fakeredis.aioredis.FakeRedis(server=kb.server)
    kb.redis = lambda: redis
    monkeypatch.setattr(delete_mod, "unindex_deleted_fact", cq.unindex_deleted_fact)
    kb.redis_client.hset("fact:f1", "metadata", json.dumps(owned))
    assert await cq.assign_to_category(redis, "f1", "c1")
    drop = kb._cleanup_fact_mappings

    async def _overtaken(*args) -> None:
        await _written_again(kb, stored, **owned)
        assert await cq.assign_to_category(redis, "f1", "c1")
        await drop(*args)

    kb._cleanup_fact_mappings = _overtaken

    assert (await _deleted(kb, by))["status"] == "success"
    held_by = ["user:kb:facts:u1", "org:kb:facts:o1", cq.FACTS_KEY.format("c1")]
    assert [kb.redis_client.sismember(key, "f1") for key in held_by] == [1, 1, 1]


@_BOTH_DELETES
async def test_a_row_written_as_the_hash_is_taken_keeps_the_category(stored, monkeypatch, by) -> None:
    """#24338: the write has stored its row and not yet its hash, so only the old hash names the category."""
    kb, take = _KB(), cq.take_fact_hash_as_read
    redis = fakeredis.aioredis.FakeRedis(server=kb.server)
    kb.redis = lambda: redis
    monkeypatch.setattr(delete_mod, "unindex_deleted_fact", cq.unindex_deleted_fact)
    kb.redis_client.hset("category:c1", "name", "c")
    assert await cq.assign_to_category(redis, "f1", "c1")

    async def _row_first(*args):
        stored.rows[(KnowledgeFact, "f1")] = KnowledgeFact(id="f1", content="clean", metadata_json={})
        return await take(*args)

    monkeypatch.setattr(delete_mod, "take_fact_hash_as_read", _row_first)

    assert (await _deleted(kb, by))["status"] == "success"
    assert kb.redis_client.hget("fact:f1", "category_id") == b"c1"
    assert kb.redis_client.sismember(cq.FACTS_KEY.format("c1"), "f1")
    assert kb.redis_client.hget("category:c1", "fact_count") == b"1"


@pytest.mark.parametrize(
    "fact, category",
    [(None, True), ({"content": "x"}, False), ({"category_id": "c2"}, True)],
    ids=["fact-gone", "category-gone", "put-in-another"],
)
async def test_a_category_is_not_restored_over_what_happened_since(fact, category) -> None:
    redis = fakeredis.aioredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)
    if fact:
        await redis.hset("fact:f1", mapping=fact)
    if category:
        await redis.hset("category:c1", "name", "c")

    await cq.restore_category(redis, "f1", "c1")

    assert await redis.hgetall("fact:f1") == (fact or {})
    assert not await redis.sismember(cq.FACTS_KEY.format("c1"), "f1")


async def test_a_failed_look_for_a_newer_row_does_not_undo_the_delete(stored, monkeypatch) -> None:
    kb = _KB()
    monkeypatch.setattr("knowledge.fact_store.while_stored", AsyncMock(side_effect=ConnectionError("down")))

    assert (await kb.delete_fact_if_unchanged("f1", _CHECKED))["status"] == "success"


@_BOTH_DELETES
async def test_a_delete_that_nothing_overtook_cleans_the_projections(stored, by) -> None:
    kb = _KB()

    assert (await _deleted(kb, by))["status"] == "success"
    assert not kb.redis_client.exists("fact:f1", "content_hash:%s" % fact_dedup_key("old"))
    assert kb._decrement_stat.await_count == 2


async def test_a_delete_by_id_that_nothing_overtook_removes_everything(stored, monkeypatch) -> None:
    """#24389: row, hash, mappings, session, pending entry, ownership and category entry."""
    kb, owned = _KB(), {"owner_id": "u1", "unique_key": "k", "source_session_id": "s1"}
    kb.ownership_manager = KnowledgeOwnership(kb.redis_client)
    redis = fakeredis.aioredis.FakeRedis(server=kb.server)
    kb.redis = lambda: redis
    monkeypatch.setattr(delete_mod, "unindex_deleted_fact", cq.unindex_deleted_fact)
    await _written_again(kb, stored, unique_key="k", owner_id="u1")
    kb.redis_client.hset("fact:f1", "metadata", json.dumps(owned))
    assert await cq.assign_to_category(redis, "f1", "c1")

    assert (await kb.delete_fact("f1"))["status"] == "success"

    assert stored.rows == {}
    assert not kb.redis_client.exists("fact:f1", *_TAKEN_AWAY)
    gone_from = [PENDING_SET_KEY, "user:kb:facts:u1", cq.FACTS_KEY.format("c1")]
    assert [kb.redis_client.sismember(key, "f1") for key in gone_from] == [0, 0, 0]


def _mappings(content: str = "old", unique_key: str = "k") -> list[str]:
    return ["content_hash:%s" % fact_dedup_key(content), "unique_key:man_page:%s" % unique_key]


@_BOTH_DELETES
@pytest.mark.parametrize("held_by", ["f2", "f1"], ids=["taken-over", "contrast-own"])
async def test_a_mapping_goes_only_while_it_leads_to_the_deleted_fact(stored, by, held_by) -> None:
    """#24402: another fact with the same text or unique key keeps the mappings it took over."""
    kb = _KB()
    kb.redis_client.hset("fact:f1", "metadata", '{"unique_key": "k"}')
    for key in _mappings():
        kb.redis_client.set(key, held_by)

    assert (await _deleted(kb, by))["status"] == "success"
    left = [b"f2", b"f2"] if held_by == "f2" else [None, None]
    assert [kb.redis_client.get(key) for key in _mappings()] == left


@pytest.mark.parametrize("held_by", ["f2", "f1"], ids=["taken-over", "contrast-own"])
async def test_a_replaced_facts_mapping_goes_only_while_it_leads_to_it(held_by) -> None:
    """#24402: the same for the mappings a newer row under the id does not own."""
    kb = _KB()
    for key in _mappings():
        kb.redis_client.set(key, held_by)

    await kb._cleanup_replaced_mappings("f1", "old", {"unique_key": "k"}, {"content": "new", "metadata": {}})

    left = [b"f2", b"f2"] if held_by == "f2" else [None, None]
    assert [kb.redis_client.get(key) for key in _mappings()] == left


async def test_the_fixture_removes_a_row_by_id(stored) -> None:
    """Without this the by-id cases would take every fact for one stored again."""
    assert await fact_store.delete_fact("f1") is True
    assert await fact_store.delete_fact("f1") is False and stored.rows == {}


async def test_two_deletes_of_one_id_count_it_once(stored, monkeypatch) -> None:
    """The second begins while the row is there, and takes the hash before the first, which removed the row."""
    kb, begun, go = _KB(), [], asyncio.Event()

    async def _vector(fact_id: str) -> None:
        begun.append(fact_id)
        if len(begun) == 1:
            await go.wait()

    async def _row_gone(_fact_id: str) -> None:
        if not go.is_set():
            go.set()
            assert (await second)["status"] == "success"

    kb._delete_fact_from_vector_store = _vector
    monkeypatch.setattr("knowledge.fact_store._note_for_embedding_switch", _row_gone)
    second = asyncio.create_task(kb.delete_fact("f1"))
    await eventually(lambda: begun, watch=second)

    assert (await kb.delete_fact("f1"))["status"] == "success"
    assert kb._decrement_stat.await_count == 2
    assert not kb.redis_client.exists("fact:f1")


@_BOTH_DELETES
async def test_a_hash_without_content_is_removed(stored, by) -> None:
    """A hash of status fields only, as a late writer once left it: the delete takes it."""
    kb = _KB()
    kb.redis_client.delete("fact:f1")
    kb.redis_client.hset("fact:f1", mapping={"vectorization_status": "failed"})

    assert (await _deleted(kb, by))["status"] == "success"
    assert not kb.redis_client.exists("fact:f1")
