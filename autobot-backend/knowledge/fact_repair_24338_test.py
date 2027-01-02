# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24338: an administrator rebuilds the Redis entries of facts from their rows, and the counters with them."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, create_autospec

import fakeredis
import fakeredis.aioredis
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import knowledge_maintenance, knowledge_organization
from api import knowledge_projection_repair as route_mod
from api.knowledge_organization import _delete_expired_facts
from auth_middleware import check_admin_permission
from autobot_shared.api_routing.router_routes import effective_routes
from autobot_shared.content_digest import fact_dedup_key
from background_vectorization import PENDING_SET_KEY
from knowledge.bulk import BulkOperationsMixin
from knowledge.fact_delete import _ProjectionCleanupFailed, delete_facts_still_judged
from knowledge.fact_repair import repair_fact_projections, set_digest
from knowledge.fact_stream import retention_exemption_rules
from knowledge.facts import FactsMixin
from knowledge.ownership import KnowledgeOwnership
from knowledge.stats import StatsMixin
from services import kb_wipe_action
from testkit.fake_claim_store import fact_claim_store  # noqa: F401 -- autouse

_ROWS = {"f1": ("first", {"owner_id": "u1"}), "f2": ("second", {"owner_id": "u1"})}


class _KB(StatsMixin, FactsMixin):
    _stats_key = "kb:stats"

    def __init__(self) -> None:
        server = fakeredis.FakeServer()
        self.redis_client = fakeredis.FakeRedis(server=server)
        self._aio = fakeredis.aioredis.FakeRedis(server=server)
        self.ownership_manager = KnowledgeOwnership(self.redis_client)
        self.vector_store = MagicMock()
        self.vector_store._collection.count.return_value = 2
        self._schedule_bm25_refresh = MagicMock()

    def redis_ready(self) -> bool:
        return True

    def redis(self):
        return self._aio


@pytest.fixture
def rows(monkeypatch) -> dict:
    stored = dict(_ROWS)

    async def _iter(batch_size=500):
        yield [{"fact_id": fact_id} for fact_id in _ROWS]  # the walk's list, which may be behind the store

    async def _while_stored(fact_id, then) -> bool:
        if fact_id not in stored:
            return False
        await then(*stored[fact_id])
        return True

    monkeypatch.setattr("knowledge.fact_store.iter_facts", _iter)
    monkeypatch.setattr("knowledge.fact_store.while_stored", _while_stored)
    return stored


async def test_the_entries_come_back_and_the_counters_are_corrected(rows) -> None:
    kb = _KB()
    kb.redis_client.hset("kb:stats", mapping={"total_facts": 7, "total_vectors": 7})
    kb.redis_client.hset("fact:f1", "category_id", "c1")  # what no row holds; without a content f1 is not held

    report = await repair_fact_projections(kb, **_confirm("f1", "f2"))

    assert report == {
        "vectors_checked": True,
        "status": "success",
        "rebuilt": 2,
        "failed": 0,
        "counters": "corrected",
        "not_rebuilt": ["category_membership"],
        "awaiting_confirmation": 0,
        "awaiting_digest": None,
    }
    assert kb.redis_client.get("content_hash:%s" % fact_dedup_key("second")) == b"f2"
    assert kb.redis_client.smembers("user:kb:facts:u1") == {b"f1", b"f2"}
    assert kb.redis_client.smembers(PENDING_SET_KEY) == {b"f1", b"f2"}
    assert kb.redis_client.hmget("kb:stats", ["total_facts", "total_vectors"]) == [b"2", b"2"]
    assert kb.redis_client.hget("fact:f1", "category_id") == b"c1", "a rebuild removes nothing"


async def test_a_fact_deleted_during_the_rebuild_is_not_brought_back(rows) -> None:
    kb = _KB()
    del rows["f2"]

    report = await repair_fact_projections(kb, **_confirm("f1", "f2"))

    assert report["rebuilt"] == 1
    assert not kb.redis_client.exists("fact:f2")


async def test_what_could_not_be_restored_is_reported(rows) -> None:
    kb = _KB()
    kb.ownership_manager = None
    kb.vector_store._collection.count.side_effect = ConnectionError("down")
    kb.redis_client.hset("kb:stats", mapping={"total_facts": 7, "total_vectors": 7})
    write = kb.redis_client.hsetnx

    def _write(key, field, value):
        if key == "fact:f2":
            raise ConnectionError("down")
        return write(key, field, value)

    kb.redis_client.hsetnx = _write

    report = await repair_fact_projections(kb, **_confirm("f1", "f2"))

    assert (report["status"], report["rebuilt"], report["failed"]) == ("incomplete", 1, 1)
    assert (report["counters"], report["vectors_checked"]) == ("corrected", False)
    assert report["not_rebuilt"] == ["category_membership", "access_lists"]
    assert kb.redis_client.hget("kb:stats", "total_vectors") == b"7", "an unread store is no count of zero"


def _confirm(*ids: str) -> dict:
    """The two values that confirm restoring *ids*."""
    return {"confirm_restore": len(ids), "confirm_digest": set_digest(ids)}


def _confirmation(*ids: str) -> dict:
    """The two values that confirm deleting *ids*."""
    return {"confirm_count": len(ids), "confirm_digest": set_digest(ids)}


def _lease_redis(monkeypatch) -> fakeredis.FakeRedis:
    """The store the lease is taken in; each call gets a client of its own, for the loop it runs on."""
    server = fakeredis.FakeServer()

    async def _client(**_):
        return fakeredis.aioredis.FakeRedis(server=server)

    monkeypatch.setattr("autobot_shared.leader_lease.get_async_redis_client", _client)
    return fakeredis.FakeRedis(server=server)


def test_a_second_start_is_refused_while_a_rebuild_runs(rows, monkeypatch) -> None:
    async def _kb(*_args, **_kwargs):
        return _KB()

    monkeypatch.setattr(route_mod, "get_or_create_knowledge_base", _kb)
    held = _lease_redis(monkeypatch)
    app = FastAPI()
    app.include_router(knowledge_maintenance.router)
    app.dependency_overrides[check_admin_permission] = lambda: True
    client = TestClient(app)

    held.set(route_mod._LEASE_KEY, "another-worker")
    assert client.post("/rebuild-projections").status_code == 409
    assert held.get(route_mod._LEASE_KEY) == b"another-worker", "the lease of the running one stays"

    held.delete(route_mod._LEASE_KEY)
    assert [client.post("/rebuild-projections").status_code for _ in range(2)] == [200, 200], "released after each"


async def test_what_redis_holds_of_a_fact_is_not_replaced_by_its_row(rows) -> None:
    """Tags, shares and a reverted text that reached only the hash, as they can on an installation."""
    kb = _KB()
    held = {"owner_id": "u1", "tags": ["mine"], "visibility": "shared", "shared_with": ["u2"]}
    kb.redis_client.hset("fact:f1", mapping={"content": "reverted", "metadata": json.dumps(held), "timestamp": "t1"})

    await repair_fact_projections(kb, **_confirm("f2"))

    stored = kb.redis_client.hmget("fact:f1", ["content", "metadata", "timestamp"])
    assert (stored[0], json.loads(stored[1]), stored[2]) == (b"reverted", held, b"t1")
    assert kb.redis_client.sismember("user:kb:shared:u2", "f1"), "the lists follow what is served"
    assert kb.redis_client.hget("fact:f2", "content") == b"second", "a fact without a hash gets one"


async def test_a_lookup_entry_that_leads_elsewhere_stays(rows) -> None:
    kb = _KB()
    key = "content_hash:%s" % fact_dedup_key("first")
    kb.redis_client.set(key, "f9")

    await repair_fact_projections(kb, **_confirm("f1", "f2"))

    assert kb.redis_client.get(key) == b"f9"


async def test_a_count_made_while_the_rebuild_counts_is_not_written_over(rows) -> None:
    kb = _KB()
    kb.redis_client.hset("kb:stats", mapping={"total_facts": 7, "total_vectors": 7})
    count = kb._count_actual_facts

    async def _count_as_a_store_lands() -> int:
        found = await count()
        await kb._increment_stat("total_facts")
        return found

    kb._count_actual_facts = _count_as_a_store_lands

    await repair_fact_projections(kb, **_confirm("f1", "f2"))

    assert kb.redis_client.hget("kb:stats", "total_facts") == b"3"


async def test_counters_that_cannot_be_read_are_not_corrected(rows) -> None:
    kb = _KB()
    kb.redis_client.hset("kb:stats", mapping={"total_facts": 2, "total_vectors": 2})
    kb._aio.hgetall = AsyncMock(side_effect=ConnectionError("down"))

    report = await repair_fact_projections(kb, **_confirm("f1", "f2"))

    assert (report["status"], report["counters"]) == ("incomplete", "unchecked")
    assert kb.redis_client.hmget("kb:stats", ["total_facts", "total_vectors"]) == [b"2", b"2"]


async def test_a_counter_that_is_no_whole_number_is_set_to_the_count(rows) -> None:
    kb = _KB()
    kb.redis_client.hset("kb:stats", mapping={"total_facts": "2.0", "total_vectors": 2})

    report = await repair_fact_projections(kb, **_confirm("f1", "f2"))

    assert report["counters"] == "corrected"
    assert kb.redis_client.hget("kb:stats", "total_facts") == b"2"


async def test_a_counter_does_not_go_below_zero() -> None:
    kb = _KB()

    await kb._decrement_stat("total_facts")
    kb.redis_client.hset("kb:stats", "total_vectors", 1)
    await kb._decrement_stat("total_vectors", 2)

    assert kb.redis_client.hmget("kb:stats", ["total_facts", "total_vectors"]) == [None, b"0"]


def test_the_repair_is_started_by_an_administrator_on_the_maintenance_router(rows, monkeypatch) -> None:
    async def _kb(*_args, **_kwargs):
        return _KB()

    monkeypatch.setattr(route_mod, "get_or_create_knowledge_base", _kb)
    _lease_redis(monkeypatch)
    app = FastAPI()
    app.include_router(knowledge_maintenance.router)
    app.dependency_overrides[check_admin_permission] = lambda: True

    response = TestClient(app).post(
        "/rebuild-projections", json={"confirm_restore": 2, "confirm_digest": set_digest(["f1", "f2"])}
    )

    assert response.status_code == 200 and response.json()["rebuilt"] == 2
    (route,) = [m.route for m in effective_routes(app) if m.path == "/rebuild-projections"]
    assert check_admin_permission in [dependency.call for dependency in route.dependant.dependencies]


@pytest.mark.parametrize("confirmed", [None, 1, 3])
async def test_a_fact_redis_does_not_hold_is_not_restored_without_its_number(rows, confirmed) -> None:
    kb = _KB()

    report = await repair_fact_projections(kb, confirmed, set_digest(["f1", "f2"]))

    assert (report["rebuilt"], report["awaiting_confirmation"]) == (0, 2)
    assert not kb.redis_client.exists("fact:f1", "fact:f2")
    assert (await repair_fact_projections(kb, **_confirm("f1", "f2")))["rebuilt"] == 2


@pytest.fixture
def deletable(rows, monkeypatch) -> dict:
    """The rows as the one delete and the walk see them: what is deleted is gone from both."""

    async def _iter(batch_size=500):
        yield [{"fact_id": fact_id} for fact_id in list(rows)]

    async def _load(fact_id):
        held = rows.get(fact_id)
        if held is None:
            return None
        created = datetime(2000, 1, int(fact_id[1:]), tzinfo=timezone.utc)
        return {"content": held[0], "metadata": held[1], "content_hash": None, "created_at": created}

    async def _delete_as_checked(fact_id, checked, before_delete):
        await before_delete()
        return "removed" if rows.pop(fact_id, None) else "gone"

    monkeypatch.setattr("knowledge.fact_store.iter_facts", _iter)
    monkeypatch.setattr("knowledge.fact_store.load_fact", _load)
    monkeypatch.setattr("knowledge.fact_store.delete_fact_as_checked", _delete_as_checked)
    return rows


def _held(metadata: dict) -> _KB:
    """A knowledge base holding both facts, with *metadata* on the first."""
    kb = _KB()
    kb.ensure_initialized = MagicMock()
    kb._vector_delete_or_none = AsyncMock(return_value=None)
    for fact_id, (content, stored) in _ROWS.items():
        held = {**stored, **(metadata if fact_id == "f1" else {})}
        kb.redis_client.hset("fact:%s" % fact_id, mapping={"content": content, "metadata": json.dumps(held)})
    return kb


async def _stays_deleted(kb: _KB, rows: dict) -> None:
    report = await repair_fact_projections(kb, **_confirm("f1"))

    assert report["awaiting_confirmation"] == 0
    assert "f1" not in rows and not kb.redis_client.exists("fact:f1")
    assert "f2" in rows and kb.redis_client.exists("fact:f2")


async def test_a_rebuild_does_not_bring_back_what_retention_deleted(deletable) -> None:
    kb = _held({"created_at": "2000-01-01T00:00:00+00:00"})

    assert await _delete_expired_facts(kb, ["f1", "f2"], datetime(2001, 1, 1, tzinfo=timezone.utc)) == (1, [], [])

    await _stays_deleted(kb, deletable)


async def test_a_rebuild_does_not_bring_back_a_deleted_orphan(deletable, monkeypatch, tmp_path) -> None:
    kb = _held({"source": "autobot_documentation", "file_path": "gone.md"})
    await asyncio.to_thread((tmp_path / "kept.md").write_text, "x", encoding="utf-8")
    monkeypatch.setattr(knowledge_maintenance, "PATH", SimpleNamespace(PROJECT_ROOT=tmp_path))
    monkeypatch.setattr(knowledge_maintenance, "get_or_create_knowledge_base", AsyncMock(return_value=kb))

    answer = await knowledge_maintenance.cleanup_orphaned_facts(
        admin_check=True, req=MagicMock(), dry_run=False, **_confirmation("f1")
    )

    assert answer["deleted_count"] == 1
    await _stays_deleted(kb, deletable)


async def test_a_rebuild_does_not_bring_back_what_a_wipe_removed(deletable, monkeypatch) -> None:
    kb = _KB()

    async def _delete_through(ceiling) -> int:
        removed = len(deletable)
        deletable.clear()
        return removed

    monkeypatch.setattr("knowledge.fact_store.delete_facts_through", _delete_through)
    monkeypatch.setattr(kb_wipe_action, "execute_redis", lambda record, scope, stop=None: None)
    monkeypatch.setattr(kb_wipe_action, "clear_chroma", AsyncMock())
    scope = {"rows_through": "2027-01-01T00:00:00+00:00", "redis": [], "collections": []}

    record = await kb_wipe_action._wipe(MagicMock(), scope, False)

    assert record["rows"] == 2
    report = await repair_fact_projections(kb, confirm_restore=0)
    assert (report["rebuilt"], report["awaiting_confirmation"]) == (0, 0)
    assert not kb.redis_client.exists("fact:f1", "fact:f2")


@pytest.mark.parametrize("store", ["none", "raises"])
async def test_without_a_store_to_ask_only_the_fact_counter_is_corrected(rows, store) -> None:
    kb = _KB()
    if store == "none":
        kb.vector_store = None
    else:
        kb.vector_store._collection.count.side_effect = ConnectionError("down")
    kb.redis_client.hset("kb:stats", mapping={"total_facts": 7, "total_vectors": 7})

    report = await repair_fact_projections(kb, **_confirm("f1", "f2"))

    assert (report["status"], report["counters"], report["vectors_checked"]) == ("incomplete", "corrected", False)
    assert kb.redis_client.hmget("kb:stats", ["total_facts", "total_vectors"]) == [b"2", b"7"]


async def test_a_hash_of_status_notes_alone_is_not_a_fact_redis_holds(rows) -> None:
    kb = _KB()
    kb.redis_client.hset("fact:f1", "vectorization_status", "failed")

    report = await repair_fact_projections(kb)

    assert (report["rebuilt"], report["awaiting_confirmation"]) == (0, 2)
    assert not kb.redis_client.hexists("fact:f1", "content")


_OLD = {"created_at": "2000-01-01T00:00:00+00:00"}


@pytest.mark.parametrize("newer", ["metadata", "content"])
async def test_a_row_newer_than_its_stale_hash_is_not_deleted(deletable, newer) -> None:
    kb = _held(_OLD)
    content, metadata = deletable["f1"]
    if newer == "metadata":
        deletable["f1"] = (content, {**metadata, "created_at": "2027-01-01T00:00:00+00:00"})
    else:
        deletable["f1"] = ("written since", {**metadata, **_OLD})

    assert await _delete_expired_facts(kb, ["f1"], datetime(2001, 1, 1, tzinfo=timezone.utc)) == (0, [], [])

    assert "f1" in deletable and kb.redis_client.exists("fact:f1")


async def test_a_delete_whose_clean_up_failed_is_named_incomplete_and_refreshes_search(deletable) -> None:
    kb = _held(_OLD)
    kb._drop_left_projections = AsyncMock(side_effect=_ProjectionCleanupFailed("down"))

    assert await _delete_expired_facts(kb, ["f1"], datetime(2001, 1, 1, tzinfo=timezone.utc)) == (0, ["f1"], [])
    kb._schedule_bm25_refresh.assert_called()


async def test_an_error_on_a_later_fact_still_refreshes_search(deletable) -> None:
    kb = _held(_OLD)
    kb.delete_fact_if_unchanged = AsyncMock(side_effect=[{"status": "success"}, ConnectionError("down")])

    with pytest.raises(ConnectionError):
        await delete_facts_still_judged(kb, ["f1", "f2"], lambda *_: True)

    kb._schedule_bm25_refresh.assert_called_once()


async def test_a_row_that_appears_after_the_check_is_not_restored(rows, monkeypatch) -> None:
    walks = iter([["f1"], ["f1", "f2"]])

    async def _iter(batch_size=500):
        yield [{"fact_id": fact_id} for fact_id in next(walks)]

    monkeypatch.setattr("knowledge.fact_store.iter_facts", _iter)
    kb = _KB()

    assert (await repair_fact_projections(kb, **_confirm("f1")))["rebuilt"] == 1
    assert not kb.redis_client.exists("fact:f2")


async def test_a_rebuild_does_not_bring_back_a_removed_duplicate(deletable, monkeypatch) -> None:
    kb = _held({})
    deletable["f2"] = deletable["f1"]
    kb.redis_client.hset("fact:f2", mapping={"content": "first", "metadata": json.dumps(deletable["f1"][1])})
    monkeypatch.setattr(knowledge_maintenance, "get_or_create_knowledge_base", AsyncMock(return_value=kb))

    answer = await knowledge_maintenance.deduplicate_facts(
        admin_check=True, req=MagicMock(), dry_run=False, **_confirmation("f2")
    )

    assert (answer["deleted_count"], answer["not_deleted"]) == (1, [])
    assert (await repair_fact_projections(kb, confirm_restore=0))["awaiting_confirmation"] == 0
    assert list(deletable) == ["f1"] and not kb.redis_client.exists("fact:f2")


@pytest.mark.parametrize("confirm, sent", [(False, 0), (True, 1)], ids=["unconfirmed", "confirmed"])
async def test_the_bulk_delete_route_asks_for_confirmation_and_answers(monkeypatch, confirm, sent) -> None:
    kb = create_autospec(BulkOperationsMixin, instance=True)
    kb.bulk_delete.return_value = {"status": "success", "deleted": 1, "errors": 1, "total": 2}
    monkeypatch.setattr(knowledge_maintenance, "get_or_create_knowledge_base", AsyncMock(return_value=kb))
    app = FastAPI()
    app.include_router(knowledge_maintenance.router)
    app.dependency_overrides[check_admin_permission] = lambda: True

    response = TestClient(app).request("DELETE", "/bulk", json={"fact_ids": ["f1", "f2"], "confirm": confirm})

    assert (response.status_code, kb.bulk_delete.await_count) == (200 if confirm else 400, sent)
    if confirm:
        assert response.json()["errors"] == ["1 facts were not deleted"]


@pytest.mark.parametrize(
    "confirm",
    [(None, None), (2, ["f1"]), (1, ["f2"]), (1, ["f1"])],
    ids=["unconfirmed", "wrong-number", "same-size-other-set", "confirmed"],
)
async def test_retention_cleanup_deletes_only_the_confirmed_number_and_no_exempt_entry(
    deletable, monkeypatch, confirm
) -> None:
    old = {"created_at": "2000-01-01T00:00:00+00:00"}
    kb = _held(old)
    exempt = {**_ROWS["f2"][1], **old, "category": retention_exemption_rules()}
    kb.redis_client.hset("fact:f2", "metadata", json.dumps(exempt))
    kb.ownership_manager.get_organization_facts = AsyncMock(return_value=["f1", "f2"])
    monkeypatch.setattr(knowledge_organization, "get_or_create_knowledge_base", AsyncMock(return_value=kb))
    user = {"org_id": "o1", "role": "org_admin"}

    count, named = confirm
    digest = None if named is None else set_digest(named)

    answer = await knowledge_organization.cleanup_organization_knowledge(MagicMock(), user, 30, count, digest)

    done = confirm == (1, ["f1"])
    assert (answer["deleted_count"], answer["awaiting_confirmation"]) == ((1, 0) if done else (0, 1))
    assert answer["awaiting_digest"] == (None if done else set_digest(["f1"]))
    assert ("f1" in deletable, "f2" in deletable) == (not done, True)


async def test_a_confirmation_of_another_set_of_the_same_size_restores_nothing(rows) -> None:
    kb = _KB()
    kb.redis_client.hset("fact:f2", mapping={"content": "second", "metadata": "{}"})
    asked = await repair_fact_projections(kb)  # f1 is the one waiting
    kb.redis_client.delete("fact:f2")
    kb.redis_client.hset("fact:f1", mapping={"content": "first", "metadata": "{}"})  # now f2 is

    report = await repair_fact_projections(kb, asked["awaiting_confirmation"], asked["awaiting_digest"])

    assert (report["awaiting_confirmation"], report["awaiting_digest"]) == (1, set_digest(["f2"]))
    assert not kb.redis_client.exists("fact:f2")
