# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Stale category-index ids are proposed for removal, checked against the durable store (#22223, #17038)."""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from knowledge import fact_store
from knowledge.category_keys import FACTS_KEY, QUARANTINED_KEY
from knowledge.category_stale_ids import drop_stale_ids, find_stale_ids
from services import (
    approval_gate_service,
)
from services import category_stale_ids_action as action
from services import category_stale_ids_proposals as proposals
from services.audit import audit as audit_store
from testkit.fake_async_session import FakeAsyncSession, FakeResult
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
    async def existing(fact_ids) -> set[str]:
        return {f for f in fact_ids if f in present}

    return existing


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

    async def broken(fact_ids) -> set[str]:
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
    monkeypatch.setattr(
        "user_management.database.get_async_session_factory",
        lambda: lambda: FakeAsyncSession(results=[FakeResult(list(contexts))]),
    )
    return created, contexts


@pytest.mark.asyncio
async def test_a_durable_row_with_a_missing_hash_is_never_proposed(monkeypatch, filed):
    created, _ = filed
    kb = await _kb_with_gone_ids()

    async def existing(fact_ids):
        return {f for f in fact_ids if f == "gone"}

    monkeypatch.setattr(fact_store, "existing_fact_ids", existing)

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
    monkeypatch.setattr(fact_store, "existing_fact_ids", lambda fact_ids: _none())
    contexts.append({"action": "category_stale_ids_drop", "category_id": "cat1", "fact_ids": ["gone", "held_gone"]})

    assert await proposals.propose_stale_category_ids(kb.redis()) == []
    assert created == []


async def _none():
    return set()


@pytest.mark.asyncio
async def test_a_category_with_more_ids_than_the_cap_gets_several_proposals_each_listing_its_ids(monkeypatch, filed):
    created, _ = filed
    kb = await _kb_with_gone_ids()
    monkeypatch.setattr(fact_store, "existing_fact_ids", lambda fact_ids: _none())
    monkeypatch.setattr(proposals, "MAX_IDS_PER_PROPOSAL", 1)

    assert len(await proposals.propose_stale_category_ids(kb.redis())) == 2
    assert [c["context"]["fact_ids"] for c in created] == [["gone"], ["held_gone"]]
    assert all(c["context"]["fact_ids"][0] in c["description"] for c in created)


@pytest.mark.asyncio
async def test_the_sweep_reads_sets_with_sscan_and_checks_the_durable_store_per_bounded_batch(monkeypatch):
    kb = await _kb_with_gone_ids()
    batches = []

    async def existing(fact_ids):
        batches.append(list(fact_ids))
        return set()

    monkeypatch.setattr("knowledge.category_stale_ids.SWEEP_BATCH_SIZE", 1)
    redis = kb.redis()

    assert await find_stale_ids(redis, existing) == {"cat1": ["gone", "held_gone"]}
    assert batches == [["gone"], ["held_gone"]]  # ``live`` has a hash, so it never reaches the durable query
    assert not any(read[0] == "smembers" for read in redis.reads)
    assert len(redis.pipelines) == 3 and all(len(b) == 1 for pipe in redis.pipelines for b in pipe.executed)


@pytest.mark.asyncio
async def test_a_failing_stale_id_trigger_is_logged_and_does_not_raise(monkeypatch):
    errors = []

    async def broken(redis):
        raise ConnectionError("durable store down")

    monkeypatch.setattr(proposals, "propose_stale_category_ids", broken)
    monkeypatch.setattr(proposals, "logger", SimpleNamespace(error=lambda *a: errors.append(a), info=lambda *a: None))

    assert await proposals.propose_stale_category_ids_logged(object()) is None
    assert len(errors) == 1 and "nothing removed" in errors[0][0]


# -- execute_category_stale_ids_drop ---------------------------------------------------------------------------


class _Audit:
    """Stands in for the durable audit store; ``refuse_attempt`` makes the attempt row unwritable."""

    def __init__(self, kb: CategoryKB, refuse_attempt: bool = False):
        self.rows, self.refuse_attempt, self.kb = [], refuse_attempt, kb

    async def record_committed(self, event) -> bool:
        if event.outcome == "attempted" and self.refuse_attempt:
            return False
        self.rows.append((event, set(self.kb.redis().sets[FACTS])))  # the category set at the moment of the write
        return True


def _approval():
    context = {"category_id": "cat1", "fact_ids": ["gone"]}
    return SimpleNamespace(id="approval-1", context=context, decided_by_user="admin")


async def _run_drop(monkeypatch, audit: _Audit, session=None):
    kb = audit.kb
    monkeypatch.setattr(audit_store, "record_committed", audit.record_committed)

    async def get_kb():
        return kb

    monkeypatch.setattr("knowledge_factory.get_knowledge_base_async", get_kb)
    monkeypatch.setattr(fact_store, "existing_fact_ids", lambda fact_ids: _none())
    await action.execute_category_stale_ids_drop(_approval(), session or FakeAsyncSession())


@pytest.mark.asyncio
async def test_the_attempt_row_is_written_before_the_removal_and_the_outcome_links_to_it(monkeypatch):
    audit = _Audit(await _kb_with_gone_ids())

    await _run_drop(monkeypatch, audit)

    (attempt, during_attempt), (outcome, after_outcome) = audit.rows
    assert (attempt.outcome, outcome.outcome) == ("attempted", "success")
    assert "gone" in during_attempt and "gone" not in after_outcome
    assert outcome.metadata["attempt_id"] == attempt.id and outcome.metadata["removed"] == ["gone"]


@pytest.mark.asyncio
async def test_an_unwritable_attempt_refuses_with_503_and_removes_nothing(monkeypatch):
    audit = _Audit(await _kb_with_gone_ids(), refuse_attempt=True)

    with pytest.raises(HTTPException) as refused:
        await _run_drop(monkeypatch, audit)

    assert refused.value.status_code == 503
    assert "gone" in audit.kb.redis().sets[FACTS] and audit.rows == []


@pytest.mark.asyncio
async def test_a_failed_removal_leaves_a_failed_outcome_linked_to_the_attempt(monkeypatch):
    audit = _Audit(await _kb_with_gone_ids())

    async def broken(*args, **kwargs):
        raise ConnectionError("redis down")

    monkeypatch.setattr("knowledge.category_stale_ids.drop_stale_ids", broken)

    with pytest.raises(ConnectionError):
        await _run_drop(monkeypatch, audit)

    (attempt, _), (outcome, _) = audit.rows
    assert outcome.outcome == "failed" and outcome.metadata["attempt_id"] == attempt.id
    assert outcome.metadata["failure"] == "ConnectionError"


@pytest.mark.asyncio
async def test_a_failing_approval_comment_still_leaves_the_success_outcome(monkeypatch):
    audit = _Audit(await _kb_with_gone_ids())

    with pytest.raises(RuntimeError):
        await _run_drop(monkeypatch, audit, FakeAsyncSession(commit_error=RuntimeError("db down")))

    (attempt, _), (outcome, _) = audit.rows
    assert outcome.outcome == "success" and outcome.metadata["attempt_id"] == attempt.id
