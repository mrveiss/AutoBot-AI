# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Vectors whose fact is gone are counted, and removed only after approval (#23099).

Fakes only: no real Redis, ChromaDB or database is touched.
"""

import types
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest

from knowledge.fact_delete import VECTOR_DELETE_FAILURES_STAT, FactDeleteMixin
from services import kb_leftover_vectors as leftovers
from services import kb_maintenance_delete_action as action
from services.kb_maintenance_candidates import maintenance_selector
from services.kb_maintenance_delete_21383_test import _approval, _session
from services.kb_maintenance_delete_request import request_operator_delete
from tests.helpers._audit_double import audit_log_shim

GONE, ROW, HASH, WAITING = (str(uuid.UUID(int=n)) for n in range(1, 5))
SELECTOR = maintenance_selector(leftovers.LEFTOVER_VECTORS)


class FakeCollection:
    """``get`` pages and ``delete`` by ids, as the Chroma collection answers them."""

    def __init__(self, rows: dict):
        self.rows, self.deleted = rows, []

    def get(self, limit, offset, include):
        page = list(self.rows.items())[offset : offset + limit]
        return {"ids": [i for i, _ in page], "metadatas": [m for _, m in page]}

    def delete(self, ids):
        self.deleted.extend(ids)
        for entry_id in ids:
            self.rows.pop(entry_id, None)


def _pipeline(kb):
    reads: list = []
    pipe = MagicMock()
    pipe.exists.side_effect = lambda key: reads.append(lambda: int(key.removeprefix("fact:") in kb.hashes))
    pipe.sismember.side_effect = lambda key, member: reads.append(lambda: int(member in kb.pending))
    pipe.execute.side_effect = lambda: [read() for read in reads]
    return pipe


class FakeKB(FactDeleteMixin):
    """The real counter settlement over a fake collection and fake Redis."""

    chromadb_collection = "kb_facts"
    _stats_key = "kb:stats"

    def __init__(self, rows: dict):
        self.collection = FakeCollection(rows)
        self.vector_store = types.SimpleNamespace(_collection=self.collection)
        self.hashes, self.pending, self.stats = {HASH}, {WAITING}, {VECTOR_DELETE_FAILURES_STAT: "5"}
        self.redis_client = MagicMock()
        self.redis_client.pipeline.side_effect = lambda: _pipeline(self)

    def redis(self):
        async def _hget(key, field):
            return self.stats.get(field)

        async def _hset(key, field, value):
            self.stats[field] = str(value)

        return types.SimpleNamespace(hget=_hget, hset=_hset)


@pytest.fixture
def world(monkeypatch):
    rows = {
        "seeded": {"fact_id": GONE},
        "of-row": {"fact_id": ROW},
        HASH: {"_node_type": "TextNode", "document_id": "None"},
        "of-waiting": {"fact_id": WAITING},
        "foreign": {"document_id": "a-document", "chunk_id": "foreign"},
    }
    kb = FakeKB(rows)
    durable, created, waiting = {ROW}, [], []

    class Gate:
        def __init__(self, session):
            pass

        async def create_approval(self, **kwargs):
            created.append(kwargs)
            return types.SimpleNamespace(id=uuid.uuid4(), status="pending")

    async def _existing(fact_ids):
        return set(fact_ids) & durable

    async def _count():
        return len(durable)

    async def _pending(session, name, same_scope=None, *, or_sent_back=False):
        return next((a for a in waiting if same_scope(a.context)), None)

    monkeypatch.setattr("services.approval_gate_service.ApprovalGateService", Gate)
    monkeypatch.setattr(action, "pending_approval", _pending)
    monkeypatch.setattr("knowledge.fact_store.existing_fact_ids", _existing)
    monkeypatch.setattr("knowledge.fact_store.count_facts", _count)
    audit = AsyncMock(return_value=True)
    monkeypatch.setattr("services.audit.audit.record_committed", audit_log_shim(audit))
    monkeypatch.setattr(action, "_kb", AsyncMock(return_value=kb))
    monkeypatch.setattr(action, "review_kb_proposal", AsyncMock(return_value=False))
    return types.SimpleNamespace(kb=kb, durable=durable, created=created, waiting=waiting, audit=audit)


async def _propose(world) -> dict:
    census = await leftovers.leftover_census(world.kb)
    await request_operator_delete(_session(), SELECTOR, census.leftovers, "operator")
    return world.created[-1]["context"]["plan"]


@pytest.mark.asyncio
async def test_the_dry_run_reports_the_seeded_leftover_and_leaves_it(world):
    census = await leftovers.leftover_census(world.kb)

    report = census.report()
    assert census.leftovers == [["vector", "seeded", GONE]]
    assert (report["leftovers_count"], report["unnamed_sample"], report["waiting_count"]) == (1, ["foreign"], 1)
    assert world.kb.collection.deleted == [] and world.kb.stats[VECTOR_DELETE_FAILURES_STAT] == "5"


@pytest.mark.asyncio
async def test_approval_removes_the_leftover_and_nothing_else_and_settles_the_counter(world):
    plan = await _propose(world)

    await action.execute_maintenance_delete(_approval(plan), _session())

    assert world.kb.collection.deleted == ["seeded"]
    assert sorted(world.kb.collection.rows) == sorted(["of-row", HASH, "of-waiting", "foreign"])
    assert world.kb.stats[VECTOR_DELETE_FAILURES_STAT] == "0"
    assert "'vector_delete_failures': {'before': 5, 'after': 0}" in str(world.audit.await_args_list[-1])
    world.kb.redis_client.sadd.assert_not_called()


@pytest.mark.asyncio
async def test_the_counter_keeps_the_leftovers_that_were_not_in_the_proposal(world):
    plan = await _propose(world)
    world.kb.collection.rows["later"] = {"fact_id": str(uuid.uuid4())}

    await action.execute_maintenance_delete(_approval(plan), _session())

    assert "later" in world.kb.collection.rows and world.kb.stats[VECTOR_DELETE_FAILURES_STAT] == "1"


@pytest.mark.asyncio
async def test_a_fact_that_came_back_keeps_its_vector(world):
    plan = await _propose(world)
    world.durable.add(GONE)
    session = _session()

    await action.execute_maintenance_delete(_approval(plan), session)

    assert world.kb.collection.deleted == []
    assert "Left as they are: 1 (seeded)" in session.add.call_args.args[0].body


@pytest.mark.asyncio
async def test_a_fact_written_under_the_id_during_the_removal_is_queued_again(world):
    plan = await _propose(world)
    delete = world.kb.collection.delete

    def _delete(ids):
        delete(ids)
        world.durable.add(GONE)

    world.kb.collection.delete = _delete

    await action.execute_maintenance_delete(_approval(plan), _session())

    world.kb.redis_client.sadd.assert_called_once_with("kb:vectorize:pending", GONE)


@pytest.mark.asyncio
async def test_a_delete_that_removes_nothing_is_a_failure(world):
    plan = await _propose(world)
    world.kb.collection.delete = lambda ids: None

    with pytest.raises(RuntimeError, match="0 of 1"):
        await action.execute_maintenance_delete(_approval(plan), _session())

    assert world.kb.stats[VECTOR_DELETE_FAILURES_STAT] == "1"


@pytest.mark.asyncio
@pytest.mark.parametrize("breaks", ["rows", "hashes", "entries"])
async def test_a_failed_read_is_an_error_and_nothing_is_removed(world, monkeypatch, breaks):
    plan = await _propose(world)
    down = ConnectionError("down")
    if breaks == "rows":
        monkeypatch.setattr("knowledge.fact_store.existing_fact_ids", AsyncMock(side_effect=down))
    elif breaks == "hashes":
        world.kb.redis_client.pipeline.side_effect = down
    else:
        world.kb.collection.get = MagicMock(side_effect=down)

    with pytest.raises(ConnectionError):
        await action.execute_maintenance_delete(_approval(plan), _session())

    assert world.kb.collection.deleted == [] and world.kb.stats[VECTOR_DELETE_FAILURES_STAT] == "5"


@pytest.mark.asyncio
@pytest.mark.parametrize("empty", ["no_rows", "nothing_named_exists"])
async def test_an_empty_looking_fact_store_is_refused(world, empty):
    world.durable.clear()
    if empty == "nothing_named_exists":
        world.durable.add("some-other-fact")
        world.kb.hashes.clear()

    with pytest.raises(leftovers.LeftoverCheckRefused):
        await leftovers.leftover_census(world.kb)


@pytest.mark.parametrize(
    "entry_id, metadata, named",
    [
        ("e", {"fact_id": "f"}, "f"),
        ("e", {"_node_type": "TextNode", "document_id": "f"}, "f"),
        (GONE, {"_node_type": "TextNode", "document_id": "None"}, GONE),
        ("chunk_1", {"_node_type": "TextNode"}, None),
        (GONE, {"document_id": "a-document"}, None),
        (GONE, None, None),
    ],
)
def test_the_fact_an_entry_names(entry_id, metadata, named):
    assert leftovers.named_fact(entry_id, metadata) == named


@pytest.mark.asyncio
async def test_the_operator_proposal_is_on_the_operator_channel_and_is_not_filed_twice(world):
    plan = await _propose(world)
    filed = world.created[-1]
    assert (filed["context"]["channel"], filed["requested_by_agent"]) == ("operator", "kb-maintenance:operator")
    context = {"action": action.ACTION, "plan": plan}
    world.waiting.append(types.SimpleNamespace(id=uuid.uuid4(), status="pending", context=context))

    reply = await request_operator_delete(_session(), SELECTOR, plan["entries"], "operator")

    assert len(world.created) == 1 and reply["approval_id"] == str(world.waiting[0].id)
