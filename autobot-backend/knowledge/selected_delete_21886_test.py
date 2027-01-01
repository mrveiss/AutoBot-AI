# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``delete_selected_facts`` deletes what is still as listed, and keeps the collections true (#21886, #21383).

``KnowledgeBase`` here is a small knowledge base whose deletes are the real ones; the tests of the approved
collection deletes use it too. Real: the selected-facts and collection deletes, ``bulk_delete``,
``delete_fact_as_listed``, the fingerprints and the read of a fact. In memory: Redis and the durable rows.
``delete_fact_if_unchanged`` is a faithful stand-in for the one write they all end in: it compares the row, then
removes the row and the hash. In this file it carries the production cache wrapper, so the retrieval-cache bump on
this path is the real wrapper's.
"""

import json
from unittest.mock import AsyncMock

import pytest

from autobot_shared.redis_utils import decode_redis_value
from knowledge import retrieval_invalidation
from knowledge.bulk import BulkOperationsMixin
from knowledge.collections import CollectionsMixin
from knowledge.fact_delete import FACT_NOT_FOUND
from knowledge.fact_projection import FactProjectionMixin
from knowledge.retrieval_invalidation import WRITE_ENTRY_POINTS, invalidates_retrieval_caches
from knowledge.selected_delete import SelectedFactsDeleteMixin
from testkit.fake_redis_pipeline import FakePipeline

CHECKED_DELETE = next(e for e in WRITE_ENTRY_POINTS if e.qualname == "KnowledgeBase.delete_fact_if_unchanged")


class SyncStore:
    """The reads the mixins make on ``redis_client``."""

    def __init__(self, hashes: dict) -> None:
        self.hashes = hashes

    def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    def hmget(self, key, *names):
        wanted = names[0] if names and isinstance(names[0], list) else names
        return [self.hashes.get(key, {}).get(name) for name in wanted]

    def pipeline(self):
        return FakePipeline(self)


class AsyncStore:
    """The async surface behind ``redis()``, over the same hashes."""

    def __init__(self, hashes: dict, sets: dict) -> None:
        self.hashes, self.sets = hashes, sets

    async def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    async def smembers(self, key):
        return set(self.sets.get(key, ()))

    async def srem(self, key, *members):
        self.sets.get(key, set()).difference_update(members)

    async def scard(self, key):
        return len(self.sets.get(key, ()))

    async def hset(self, key, field, value):
        self.hashes.setdefault(key, {})[field] = value

    async def delete(self, *keys):
        for key in keys:
            self.hashes.pop(key, None)
            self.sets.pop(key, None)


class KnowledgeBase(SelectedFactsDeleteMixin, CollectionsMixin, BulkOperationsMixin, FactProjectionMixin):
    """The production class's name, with the mixins under test."""

    chromadb_collection = "kb_facts"

    def __init__(self, facts: list[str], collections: dict[str, set[str]], events: list | None = None) -> None:
        self.hashes: dict[str, dict] = {}
        self.sets: dict[str, set] = {"collection:all": set(collections)}
        self.rows: dict[str, dict] = {}
        self.redis_client, self._redis = SyncStore(self.hashes), AsyncStore(self.hashes, self.sets)
        self.failing: set[str] = set()
        self.deleted: list[str] = []
        self.bm25_refreshes = 0
        self.events = events if events is not None else []
        for fid in facts:
            self.write(fid, fid)
        for number, (cid, members) in enumerate(collections.items(), start=1):
            self.hashes[f"collection:{cid}"] = {"name": f"Name {cid}", "created_at": f"t{number}"}
            for fid in members:
                self.add(cid, fid)

    def write(self, fid: str, content: str) -> None:
        """Store a fact the way a write does: the row, and the hash that shows it."""
        self.rows[fid] = {"content": content, "metadata": {}, "content_hash": None}
        self.hashes[f"fact:{fid}"] = {"content": content, "metadata": json.dumps({})}

    def add(self, cid: str, fid: str) -> None:
        self.sets.setdefault(f"collection:facts:{cid}", set()).add(fid)
        self.sets.setdefault(f"fact:collections:{fid}", set()).add(cid)
        self.hashes[f"collection:{cid}"]["fact_count"] = len(self.sets[f"collection:facts:{cid}"])

    def forget(self, fid: str) -> None:
        self.rows.pop(fid, None)
        self.hashes.pop(f"fact:{fid}", None)
        self.deleted.append(fid)
        self.events.append("delete")

    @property
    def facts(self) -> set[str]:
        return set(self.rows) | {k.removeprefix("fact:") for k in self.hashes if k.startswith("fact:")}

    @property
    def collections(self) -> dict[str, set[str]]:
        found = [key.removeprefix("collection:") for key in self.hashes if key.startswith("collection:")]
        return {cid: set(self.sets.get(f"collection:facts:{cid}", ())) for cid in found}

    async def load_fact(self, fid):
        """What ``fact_store.load_fact`` answers; a test patches it in."""
        return self.rows.get(fid)

    def redis_ready(self) -> bool:
        return True

    def redis(self):
        return self._redis

    def _decode_fact_data(self, fact_data):
        return {decode_redis_value(k): v for k, v in fact_data.items()}

    def _schedule_bm25_refresh(self) -> None:
        self.bm25_refreshes += 1

    async def delete_fact_if_unchanged(self, fact_id, checked, *, _skip_bm25_refresh=False) -> dict:
        if fact_id in self.failing:
            return {"status": "error", "message": "Knowledge operation failed"}
        if await self._read_fact_for_write(fact_id) is None:
            return {"status": "error", "message": FACT_NOT_FOUND, "fact_id": fact_id}
        if self.rows.get(fact_id) != checked:
            return {"status": "changed", "fact_id": fact_id}
        self.forget(fact_id)
        return {"status": "success", "fact_id": fact_id}


class _WrappedKB(KnowledgeBase):
    """With the production wrapper on the one write the mixin ends in."""

    delete_fact_if_unchanged = invalidates_retrieval_caches(CHECKED_DELETE.reason)(
        KnowledgeBase.delete_fact_if_unchanged
    )


@pytest.fixture
def kb(monkeypatch):
    """f1: no collection. f2: in c1 and c2. f3: in c1 only. f4: durable row only, its Redis projection is gone."""
    base = _WrappedKB(["f1", "f2", "f3", "f4"], {"c1": {"f2", "f3"}, "c2": {"f2"}})
    del base.hashes["fact:f4"]
    monkeypatch.setattr("knowledge.fact_store.load_fact", base.load_fact)
    base.bump = AsyncMock()
    monkeypatch.setattr(retrieval_invalidation, "invalidate_retrieval_caches", base.bump)
    return base


@pytest.mark.asyncio
async def test_a_fact_in_no_collection_is_deleted_and_nothing_else(kb):
    result = await kb.delete_selected_facts(await kb.fact_fingerprints(["f1"]))

    assert result["deleted_ids"] == ["f1"] == kb.deleted
    assert kb.facts == {"f2", "f3", "f4"} and kb.collections == {"c1": {"f2", "f3"}, "c2": {"f2"}}


@pytest.mark.asyncio
async def test_a_fact_in_two_collections_leaves_both_with_the_right_membership_and_count(kb):
    await kb.delete_selected_facts(await kb.fact_fingerprints(["f2"]))

    assert kb.deleted == ["f2"] and kb.collections == {"c1": {"f3"}, "c2": set()}
    assert (kb.hashes["collection:c1"]["fact_count"], kb.hashes["collection:c2"]["fact_count"]) == (1, 0)
    assert "fact:collections:f2" not in kb.sets


@pytest.mark.asyncio
async def test_a_fact_whose_projection_is_missing_but_whose_row_exists_is_listed_and_deleted(kb):
    listed = await kb.fact_fingerprints(["f4", "nope"])

    assert list(listed) == ["f4"]
    assert (await kb.delete_selected_facts(listed))["deleted_ids"] == ["f4"] and "f4" not in kb.rows


@pytest.mark.asyncio
async def test_a_row_that_changed_while_its_projection_is_missing_is_left(kb):
    listed = await kb.fact_fingerprints(["f4"])
    kb.rows["f4"]["content"] = "edited since"

    assert (await kb.delete_selected_facts(listed))["left_ids"] == ["f4"] and "f4" in kb.rows


@pytest.mark.asyncio
async def test_a_fact_that_changed_stays_in_every_collection(kb):
    listed = await kb.fact_fingerprints(["f1", "f2"])
    kb.write("f2", "edited since")

    result = await kb.delete_selected_facts(listed)

    assert (result["deleted_ids"], result["left_ids"], result["failed_ids"]) == (["f1"], ["f2"], [])
    assert kb.collections == {"c1": {"f2", "f3"}, "c2": {"f2"}} and kb.sets["fact:collections:f2"] == {"c1", "c2"}


@pytest.mark.asyncio
async def test_a_fact_whose_delete_fails_stays_in_every_collection(kb):
    kb.failing.add("f2")

    result = await kb.delete_selected_facts(await kb.fact_fingerprints(["f1", "f2"]))

    assert (result["deleted_ids"], result["failed_ids"]) == (["f1"], ["f2"])
    assert "f2" in kb.facts and kb.collections == {"c1": {"f2", "f3"}, "c2": {"f2"}}


@pytest.mark.asyncio
async def test_a_fact_someone_else_deleted_is_left_and_taken_out_of_its_collections(kb):
    listed = await kb.fact_fingerprints(["f3"])
    del kb.rows["f3"], kb.hashes["fact:f3"]

    assert (await kb.delete_selected_facts(listed))["left_ids"] == ["f3"]
    assert kb.collections["c1"] == {"f2"}


@pytest.mark.asyncio
async def test_each_deleted_fact_bumps_the_retrieval_epoch_through_the_wrapped_delete(kb):
    await kb.delete_selected_facts(await kb.fact_fingerprints(["f1", "f2"]))

    assert [call.args for call in kb.bump.await_args_list] == [(CHECKED_DELETE.reason,)] * 2
    assert kb.bm25_refreshes == 1


@pytest.mark.asyncio
async def test_a_collection_that_cannot_be_settled_is_reported_with_the_deletes(kb, monkeypatch):
    monkeypatch.setattr(kb, "_update_collection_fact_count", AsyncMock(side_effect=ConnectionError("redis went away")))

    result = await kb.delete_selected_facts(await kb.fact_fingerprints(["f1", "f2"]))

    assert sorted(result["deleted_ids"]) == ["f1", "f2"] and result["not_unlinked_ids"] == ["f2"]


@pytest.mark.asyncio
async def test_a_bulk_delete_that_breaks_reports_every_fact_as_failed(kb, monkeypatch):
    monkeypatch.setattr(kb, "bulk_delete", AsyncMock(return_value={"status": "error", "message": "down"}))

    result = await kb.delete_selected_facts(await kb.fact_fingerprints(["f1", "f2"]))

    assert (result["deleted_ids"], result["failed_ids"]) == ([], ["f1", "f2"])
    assert kb.collections == {"c1": {"f2", "f3"}, "c2": {"f2"}}
