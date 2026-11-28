# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Stale category-index ids are proposed for removal, checked against the durable store (#22223, #17038)."""

from types import SimpleNamespace

import pytest

from knowledge import fact_store
from knowledge.category_keys import FACTS_KEY, QUARANTINED_KEY
from knowledge.category_stale_ids import drop_stale_ids, find_stale_ids
from services import approval_gate_service, category_stale_ids_proposals as proposals
from testkit.read_path_fakes_16665 import CategoryKB

FACTS, HELD = FACTS_KEY.format("cat1"), QUARANTINED_KEY.format("cat1")


async def _kb_with_gone_ids() -> CategoryKB:
    """``live`` has a hash; ``gone`` and ``held_gone`` (quarantine index only) have none."""
    kb = CategoryKB()
    await kb.add_fact("live")
    kb.redis().sets[FACTS].add("gone")
    kb.redis().sets[HELD] = {"held_gone"}
    return kb


def _durable(*present: str):
    async def exists(fact_id: str) -> bool:
        return fact_id in present

    return exists


@pytest.mark.asyncio
async def test_ids_absent_from_redis_and_the_durable_store_are_listed_from_both_keys():
    kb = await _kb_with_gone_ids()

    assert await find_stale_ids(kb.redis(), _durable()) == {"cat1": ["gone", "held_gone"]}


@pytest.mark.asyncio
async def test_an_id_with_a_durable_row_but_no_redis_hash_is_never_listed():
    kb = await _kb_with_gone_ids()

    assert await find_stale_ids(kb.redis(), _durable("gone", "held_gone")) == {}


@pytest.mark.asyncio
async def test_a_durable_store_failure_is_not_read_as_nothing_stale():
    kb = await _kb_with_gone_ids()

    async def broken(fact_id: str) -> bool:
        raise ConnectionError("durable store down")

    with pytest.raises(ConnectionError):
        await find_stale_ids(kb.redis(), broken)


@pytest.mark.asyncio
async def test_dropping_removes_only_index_entries_and_keeps_an_id_whose_row_came_back():
    kb = await _kb_with_gone_ids()
    before = {key: dict(row) for key, row in kb.redis().hashes.items()}

    removed, kept = await drop_stale_ids(kb.redis(), "cat1", ["gone", "held_gone"], _durable("held_gone"))

    assert (removed, kept) == (["gone"], ["held_gone"])
    assert "gone" not in kb.redis().sets[FACTS] and "live" in kb.redis().sets[FACTS]
    assert kb.redis().sets[HELD] == {"held_gone"}
    assert kb.redis().hashes == before  # no fact hash or category hash touched


class _Db:
    def __init__(self, contexts):
        self.contexts = contexts

    async def execute(self, query):
        return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: self.contexts))

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


@pytest.fixture
def filed(monkeypatch):
    """Capture the proposals filed; the session factory and approval service are fakes."""
    created, contexts = [], []

    class Service:
        def __init__(self, db):
            pass

        async def create_approval(self, **kwargs):
            created.append(kwargs)
            return SimpleNamespace(id=f"approval-{len(created)}")

    monkeypatch.setattr(approval_gate_service, "ApprovalGateService", Service)
    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: lambda: _Db(contexts))
    return created, contexts


@pytest.mark.asyncio
async def test_a_durable_row_with_a_missing_hash_is_never_proposed(monkeypatch, filed):
    created, _ = filed
    kb = await _kb_with_gone_ids()

    async def load(fact_id):
        return {"content": "x"} if fact_id == "gone" else None

    monkeypatch.setattr(fact_store, "load_fact", load)

    assert len(await proposals.propose_stale_category_ids(kb.redis())) == 1
    assert created[0]["context"] == {
        "action": "category_stale_ids_drop",
        "category_id": "cat1",
        "fact_ids": ["held_gone"],
    }
    assert "held_gone" in created[0]["description"]


@pytest.mark.asyncio
async def test_an_id_already_proposed_or_rejected_is_not_proposed_again(monkeypatch, filed):
    created, contexts = filed
    kb = await _kb_with_gone_ids()
    monkeypatch.setattr(fact_store, "load_fact", lambda fact_id: _none())
    contexts.append({"action": "category_stale_ids_drop", "category_id": "cat1", "fact_ids": ["gone", "held_gone"]})

    assert await proposals.propose_stale_category_ids(kb.redis()) == []
    assert created == []


async def _none():
    return None
