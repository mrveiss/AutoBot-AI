# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24338: a change to a stored fact reaches its row, not only its hash; and a delete overlap fills from the new row.

Also that overlap's counters, and (#24402) the mappings an update drops.
"""

from __future__ import annotations

import json
from collections import Counter
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import fakeredis
import fakeredis.aioredis
import pytest

import knowledge.fact_delete as delete_mod
from autobot_shared.content_digest import fact_dedup_key
from autobot_shared.ssot_config import config
from background_vectorization import BackgroundVectorizer
from knowledge import fact_store
from knowledge.fact_content_hash import FactContentHashMixin
from knowledge.fact_delete import FACT_NOT_FOUND
from knowledge.fact_projection import FactProjectionMixin
from knowledge.facts import FactsMixin
from knowledge.ownership import KnowledgeOwnership
from knowledge.search_components.tag_filter import TagFilter
from knowledge.tags import TagsMixin
from knowledge.versioning import VersioningMixin
from models.knowledge_fact import KnowledgeFact
from testkit.fake_async_session import FakeAsyncSession, FakeResult
from testkit.fake_claim_store import fact_claim_store  # noqa: F401 -- autouse

_META = {"owner_id": "u1", "visibility": "private", "tags": ["old"]}


class _KB(TagsMixin, VersioningMixin, FactsMixin):
    """The real writers and the real ``update_fact``, over a fake session and a fake Redis."""

    def __init__(self) -> None:
        self.server = fakeredis.FakeServer()
        self.redis_client = fakeredis.FakeRedis(server=self.server)
        self.redis_client.hset("fact:f1", mapping={"content": "text", "metadata": json.dumps(_META)})
        self.redis_client.sadd("tag:old", "f1")
        self.ownership_manager = KnowledgeOwnership(self.redis_client)
        self.vector_store = None
        self.ensure_initialized = self._schedule_bm25_refresh = MagicMock()
        self._decrement_stat = self._increment_stat = AsyncMock()

    async def _delete_fact_from_vector_store(self, fact_id: str) -> None:
        return None

    async def _get_fact_ids_by_tags(self, tags, match_all=True):
        """The search mixin's read, which the composed class puts before ``TagsMixin``."""
        return await TagFilter(self.redis()).get_fact_ids_by_tags(tags, match_all)

    def redis(self):
        return fakeredis.aioredis.FakeRedis(server=self.server)


@pytest.fixture
def row(monkeypatch) -> KnowledgeFact:
    stored = KnowledgeFact(id="f1", content="text", metadata_json=dict(_META))

    def _remove(statement) -> FakeResult:
        assert statement.is_delete
        return FakeResult(rowcount=int(session.rows.pop((KnowledgeFact, "f1"), None) is not None))

    session = FakeAsyncSession(rows={(KnowledgeFact, "f1"): stored}, default_result=_remove)
    monkeypatch.setattr("knowledge.fact_store.get_async_session_factory", lambda: lambda: session)
    monkeypatch.setattr("knowledge.fact_store._note_for_embedding_switch", AsyncMock())
    return stored


_TAG_WRITERS = [
    ("add", lambda kb: kb.add_tags_to_fact("f1", ["new"]), ["new", "old"]),
    ("remove", lambda kb: kb.remove_tags_from_fact("f1", ["old"]), []),
    ("rename", lambda kb: kb._move_tags("f1", ["old"], [], "new"), ["new"]),
    ("delete-everywhere", lambda kb: kb.delete_tag_globally("old"), []),
    ("merge", lambda kb: kb.merge_tags(["old"], "new"), ["new"]),
]


@pytest.mark.parametrize("write, tags", [w[1:] for w in _TAG_WRITERS], ids=[w[0] for w in _TAG_WRITERS])
async def test_a_tag_change_reaches_the_row(row, write, tags) -> None:
    kb = _KB()

    await write(kb)

    assert sorted(row.metadata_json["tags"]) == tags
    assert sorted(json.loads(kb.redis_client.hget("fact:f1", "metadata"))["tags"]) == tags
    assert "updated_at" not in row.metadata_json, "tagging is not an edit of the text"


async def test_sharing_reaches_the_row(row) -> None:
    kb = _KB()

    assert (await kb.share_facts(["f1"], ["u2"], "u1", {"user_id": "u1", "role": "user"}))["shared_count"] == 1

    assert (row.metadata_json["shared_with"], row.metadata_json["visibility"]) == (["u2"], "shared")


async def test_a_revert_reaches_the_row(row) -> None:
    kb = _KB()

    assert await kb._apply_version_to_fact("f1", {"content": "an earlier text", "metadata": {"title": "then"}})

    assert (row.content, row.metadata_json["title"]) == ("an earlier text", "then")
    assert kb.redis_client.hget("fact:f1", "content") == b"an earlier text"


async def test_a_row_written_before_the_delete_looks_fills_the_old_hash(row, monkeypatch) -> None:
    """The write has stored its row and not yet its hash, so what is under the id is still the deleted fact's."""
    kb = _KB()
    monkeypatch.setattr(delete_mod, "unindex_deleted_fact", AsyncMock())
    monkeypatch.setattr(delete_mod, "invalidate_fact_rows", MagicMock())
    kb.redis_client.hset("fact:f1", mapping={"timestamp": "t1", "category_id": "c1"})
    kb.redis_client.hset("category:c1", "name", "c")

    async def _row_first(_fact_id: str) -> None:
        from knowledge import fact_store

        session = fact_store.get_async_session_factory()()
        session.rows[(KnowledgeFact, "f1")] = KnowledgeFact(id="f1", content="newer", metadata_json={})

    monkeypatch.setattr("knowledge.fact_store._note_for_embedding_switch", _row_first)

    assert (await kb.delete_fact("f1"))["status"] == "success"

    assert kb.redis_client.hmget("fact:f1", ["content", "category_id"]) == [b"newer", b"c1"]


async def test_a_tag_over_a_store_in_flight_puts_no_old_text_back(row, monkeypatch) -> None:
    """The store has written its row and, before the tag writes the hash, its hash too."""
    kb = _KB()
    row.content, row.content_hash = "newer", "the-hash-of-the-raw-newer"

    async def _the_store_lands(_fact_id: str) -> None:
        kb.redis_client.hset("fact:f1", "content", "newer")

    monkeypatch.setattr("knowledge.fact_store._note_for_embedding_switch", _the_store_lands)

    await kb.add_tags_to_fact("f1", ["new"])

    assert (row.content, row.content_hash) == ("newer", "the-hash-of-the-raw-newer")
    assert kb.redis_client.hget("fact:f1", "content") == b"newer"


async def test_a_revert_keeps_who_may_see_the_fact(row) -> None:
    kb = _KB()
    then = {"title": "then", "owner_id": "u9", "visibility": "shared", "shared_with": ["u2"]}

    await kb._apply_version_to_fact("f1", {"content": "an earlier text", "metadata": then})

    assert {key: row.metadata_json.get(key) for key in ("owner_id", "visibility", "shared_with")} == {
        "owner_id": "u1",
        "visibility": "private",
        "shared_with": None,
    }


async def test_a_revert_whose_vectors_failed_says_it_is_saved(row) -> None:
    kb = _KB()
    kb.vector_store = MagicMock()
    kb._revectorize_fact = AsyncMock(side_effect=ConnectionError("down"))
    kb.get_version = AsyncMock(return_value={"status": "success", "version": {"content": "an earlier text"}})
    kb.create_version = AsyncMock()

    answer = await kb.revert_to_version("f1", 1)

    assert (answer["status"], answer["search_stale"], row.content) == ("success", True, "an earlier text")
    assert "saved" in answer["message"]
    kb.create_version.assert_awaited_once()


# -- #24402 on the update path: a mapping another fact took over stays with it ---------------------------------

_OLD_TEXT = "content_hash:%s" % fact_dedup_key("old")
_OLD_KEY = "unique_key:man_page:k"
_HELD_BY = pytest.mark.parametrize("held_by", ["f2", "f1"], ids=["taken-over", "contrast-own"])


class _MappingKB(FactProjectionMixin, FactContentHashMixin):
    def __init__(self, held_by: str) -> None:
        self.redis_client = fakeredis.FakeRedis()
        self.redis_client.set(_OLD_TEXT, held_by)
        self.redis_client.set(_OLD_KEY, held_by)
        self._delete_fact_from_vector_store = AsyncMock()


def _left(held_by: str) -> bytes | None:
    return b"f2" if held_by == "f2" else None


@_HELD_BY
async def test_replacing_a_fact_drops_only_its_own_mappings(held_by) -> None:
    kb = _MappingKB(held_by)

    await kb._withdraw_replaced("f1", ({"content": "old"}, {"unique_key": "k"}), {"unique_key": "new"})

    assert [kb.redis_client.get(key) for key in (_OLD_TEXT, _OLD_KEY)] == [_left(held_by)] * 2


@_HELD_BY
async def test_a_content_update_drops_only_its_own_text_mapping(held_by) -> None:
    kb = _MappingKB(held_by)

    await kb._refresh_content_hash("f1", "old", "new")

    assert kb.redis_client.get(_OLD_TEXT) == _left(held_by)
    assert kb.redis_client.get("content_hash:%s" % fact_dedup_key("new")) == b"f1"


# -- the counters after a fact is stored again while its old copy is deleted: real write and delete -------------


class _CountKB(FactsMixin):
    def __init__(self) -> None:
        self.redis_client, self.vector_store, self.ownership_manager = fakeredis.FakeRedis(), None, None
        self.stats: Counter = Counter()
        self.ensure_initialized = self._schedule_bm25_refresh = MagicMock()
        self._vectorize_fact_in_chromadb = self._delete_fact_from_vector_store = AsyncMock()

    async def _increment_stat(self, field, amount=1):
        self.stats[field] += amount

    async def _decrement_stat(self, field, amount=1):
        self.stats[field] -= amount

    def redis(self):
        return self.redis_client


@pytest.fixture
def session(monkeypatch) -> FakeAsyncSession:
    def _remove(statement) -> FakeResult:
        """The row delete by id: the fake session runs no SQL, so it is done here, with the count of rows."""
        assert statement.is_delete
        return FakeResult(rowcount=int(fake.rows.pop((KnowledgeFact, "f1"), None) is not None))

    fake = FakeAsyncSession(default_result=_remove)
    monkeypatch.setattr("knowledge.fact_store.get_async_session_factory", lambda: lambda: fake)
    monkeypatch.setattr("knowledge.fact_store._note_for_embedding_switch", AsyncMock())
    monkeypatch.setattr(delete_mod, "unindex_deleted_fact", AsyncMock())
    monkeypatch.setattr(delete_mod, "invalidate_fact_rows", MagicMock())
    return fake


def _counts(kb: _CountKB) -> tuple:
    return kb.stats["total_facts"], kb.stats["total_vectors"]


@pytest.mark.parametrize("by", ["checked", "by-id"])
@pytest.mark.parametrize("stored_again", [True, False], ids=["overlap", "contrast-plain-delete"])
async def test_the_counters_match_the_rows_after_the_delete(session, monkeypatch, by, stored_again) -> None:
    kb, written = _CountKB(), []
    await kb._store_and_vectorize_fact("f1", "old", {})

    async def _write_after_the_row_went(_fact_id: str) -> None:
        if stored_again and not written:
            written.append(True)
            await kb._store_and_vectorize_fact("f1", "new", {})

    checked = await fact_store.load_fact("f1")
    monkeypatch.setattr("knowledge.fact_store._note_for_embedding_switch", _write_after_the_row_went)
    delete = kb.delete_fact("f1") if by == "by-id" else kb.delete_fact_if_unchanged("f1", checked)

    assert (await delete)["status"] == "success"
    stored = len(session.rows)
    assert stored == int(stored_again)
    assert _counts(kb) == (stored, stored)


async def test_a_text_that_replaces_one_is_not_counted_again(session) -> None:
    kb = _CountKB()

    await kb._store_and_vectorize_fact("f1", "old", {})
    await kb._store_and_vectorize_fact("f1", "new", {})

    assert _counts(kb) == (1, 1)


# -- a tag read leaves out research-quarantined facts, as the default read does ---------------------------------


async def test_a_tag_read_leaves_out_a_quarantined_fact() -> None:
    kb = _KB()
    held = {**_META, "collection": config.research_quarantine_collection}
    kb.redis_client.hset("fact:f2", mapping={"content": "unvetted", "metadata": json.dumps(held)})
    kb.redis_client.sadd("tag:old", "f1", "f2")

    by_tag = await kb.get_facts_by_tag("old", include_content=True)
    searched = await kb.search_facts_by_tags(["old"], True, 10, 0)

    assert [fact["id"] for fact in by_tag["facts"]] == ["f1"]
    assert [fact["id"] for fact in searched["facts"]] == ["f1"]


# ===== #24389: what is noted about a fact's vector never brings back the hash of a fact deleted meanwhile =====


_HASH_STORED = pytest.mark.parametrize("stored", [False, True], ids=["deleted", "contrast-stored"])


class _StatusKB(FactsMixin):
    def __init__(self, stored: bool) -> None:
        self.server = fakeredis.FakeServer()
        self.redis_client = fakeredis.FakeRedis(server=self.server)
        if stored:
            self.redis_client.hset("fact:f1", mapping={"content": "text", "metadata": "{}"})
        self._record_vector_observation = AsyncMock()

    def redis(self):
        return fakeredis.aioredis.FakeRedis(server=self.server, decode_responses=True)


def _vector_status(kb: _StatusKB) -> bytes | None:
    return kb.redis_client.hget("fact:f1", "vectorization_status")


@_HASH_STORED
async def test_a_failed_vectorization_is_noted_only_on_a_hash_that_is_there(stored) -> None:
    kb = _StatusKB(stored)

    await kb._record_failed_vectorization("f1", "no embedding")

    assert (kb.redis_client.exists("fact:f1"), _vector_status(kb)) == ((1, b"failed") if stored else (0, None))


@_HASH_STORED
async def test_a_successful_vectorization_is_noted_only_on_a_hash_that_is_there(stored) -> None:
    kb = _StatusKB(stored)

    await kb._mark_vectorization_succeeded("f1")

    assert (kb.redis_client.exists("fact:f1"), _vector_status(kb)) == ((1, b"completed") if stored else (0, None))


@_HASH_STORED
async def test_the_reconciler_notes_completion_only_on_a_hash_that_is_there(stored) -> None:
    kb = _StatusKB(stored)

    await BackgroundVectorizer()._mark_vectorization_complete(kb, "fact:f1")

    assert (kb.redis_client.exists("fact:f1"), _vector_status(kb)) == ((1, b"completed") if stored else (0, None))


async def test_sharing_a_fact_deleted_meanwhile_writes_no_hash(monkeypatch) -> None:
    kb = _StatusKB(True)
    kb.ensure_initialized = MagicMock()
    monkeypatch.setattr("knowledge.fact_store.load_fact", AsyncMock(return_value=None))  # the delete took the row

    async def _share_as_it_is_deleted(fact_id: str, user_ids: list, fact_metadata: dict) -> dict:
        kb.redis_client.delete("fact:%s" % fact_id)
        return fact_metadata

    kb.redis_client.hset("fact:f1", "metadata", json.dumps({"owner_id": "u1"}))
    kb.ownership_manager = SimpleNamespace(share_fact=_share_as_it_is_deleted)
    update, answers = kb.update_fact, []

    async def _update(*args, **kwargs) -> dict:
        answers.append(await update(*args, **kwargs))
        return answers[-1]

    kb.update_fact = _update

    with pytest.raises(RuntimeError, match="not saved"):
        await kb._share_single_fact("f1", ["u2"], "u1", {"user_id": "u1", "role": "user"})
    assert [answer["message"] for answer in answers] == [FACT_NOT_FOUND]
    assert not kb.redis_client.exists("fact:f1")
