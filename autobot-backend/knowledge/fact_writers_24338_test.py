# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24338: a change to a stored fact reaches its row, not only its hash; and a delete overlap fills from the new row."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import fakeredis
import fakeredis.aioredis
import pytest

import knowledge.fact_delete as delete_mod
from knowledge.facts import FactsMixin
from knowledge.ownership import KnowledgeOwnership
from knowledge.tags import TagsMixin
from knowledge.versioning import VersioningMixin
from models.knowledge_fact import KnowledgeFact
from testkit.fake_async_session import FakeAsyncSession, FakeResult

_META = {"owner_id": "u1", "visibility": "private", "tags": ["old"]}


class _KB(TagsMixin, VersioningMixin, FactsMixin):
    """The real writers and the real ``update_fact``, over a fake session and a fake Redis."""

    def __init__(self) -> None:
        self.server = fakeredis.FakeServer()
        self.redis_client = fakeredis.FakeRedis(server=self.server)
        self.redis_client.hset("fact:f1", mapping={"content": "text", "metadata": json.dumps(_META)})
        self.ownership_manager = KnowledgeOwnership(self.redis_client)
        self.vector_store = None
        self.ensure_initialized = self._schedule_bm25_refresh = MagicMock()
        self._decrement_stat = self._increment_stat = AsyncMock()

    async def _delete_fact_from_vector_store(self, fact_id: str) -> None:
        return None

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
    ("rename", lambda kb: kb._update_fact_tag_rename("f1", "old", "new"), ["new"]),
    ("delete-everywhere", lambda kb: kb._remove_tag_from_fact_metadata("f1", "old"), []),
    ("merge", lambda kb: kb._update_fact_tags_for_merge({"f1"}, ["old"], "new"), ["new"]),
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

    assert (await kb.share_facts(["f1"], shared_with=["u2"], shared_by="u1"))["shared_count"] == 1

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
