# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Private keys that connectors took in earlier are found, proposed for removal, and removed on a yes (#24170)."""

import base64
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.dialects import postgresql

import knowledge_base
from models.approval import Approval
from services import approval_execution, connector_key_proposals
from services.approval_gate_service import ApprovalGateService
from services.kb_cleanup_proposals import BLOCKING_STATUSES
from testkit.approval_chain import approval_chain  # noqa: F401 -- fixture
from testkit.fake_approval_session import ApprovalClaimSession, apply_update_claim
from testkit.fake_result import FakeResult

_ARMOUR = "-----{} PRIVATE " + "KEY-----"
_KEY = "\n".join([_ARMOUR.format("BEGIN"), base64.b64encode(b"\x01" * 48).decode(), _ARMOUR.format("END")])
_SHARED = {"source_type": "connector", "source_connector_id": "c1", "visibility": "system"}
_DECIDER = uuid.uuid4()


def _facts() -> dict[str, dict]:
    return {
        "f-file": {
            "content": f"notes\n{_KEY}\n",
            "metadata": {**_SHARED, "connector_type": "file_server", "path": "ops/backup.txt", "source_id": "s1"},
        },
        "f-page": {
            "content": _KEY,
            "metadata": {
                **_SHARED,
                "connector_type": "web_crawler",
                "url": "https://u:pw@example.org/a\nb",  # pragma: allowlist secret
            },
        },
        "f-own": {
            "content": _KEY,
            "metadata": {**_SHARED, "visibility": "private", "owner_id": "u1", "path": "mine/secret-plan.txt"},
        },
        "f-plain": {"content": "How to make a key.", "metadata": {**_SHARED, "path": "ops/how-to.txt"}},
    }


def _session() -> ApprovalClaimSession:
    """Answers the approval gate, and the question which proposals stand already."""

    def _answer(statement):
        columns = [c.key for c in statement.selected_columns] if getattr(statement, "is_select", False) else []
        if columns != ["context"]:
            return apply_update_claim(session, statement)
        return FakeResult([a.context for a in _approvals(session) if a.status in BLOCKING_STATUSES])

    session = ApprovalClaimSession(default_result=_answer)
    return session


def _approvals(session) -> list[Approval]:
    return [o for o in session.added if isinstance(o, Approval)]


@pytest.fixture
def world(monkeypatch, approval_chain):  # noqa: F811
    """The real proposer, gate and executor over an in-memory store, with every audit entry kept."""
    session, facts, removed = _session(), _facts(), []
    seen = SimpleNamespace(session=session, facts=facts, removed=removed, audited=approval_chain.audited, audit_ok=True)

    async def _delete(fact_id):
        assert fact_id in removed, "the audit entry comes before the removal"
        facts.pop(fact_id)
        return {"status": "success"}

    async def _iter_facts(batch_size=500, *, where=()):
        seen.where = where
        yield [{"fact_id": fact_id, **fact} for fact_id, fact in facts.items()]

    async def _load_fact(fact_id):
        return facts.get(fact_id)

    async def _record(event):
        removed.append(event.resource_id)
        seen.actor = event.actor_id
        return seen.audit_ok

    @asynccontextmanager
    async def _factory():
        yield session

    seen.kb = MagicMock(delete_fact=AsyncMock(side_effect=_delete))
    monkeypatch.setattr(approval_execution, "_DECLINED_HANDLERS", {})
    approval_chain.capture_audit(
        "services.kb_cleanup_proposals.audit_log", "services.connector_key_proposals.audit_log"
    )
    monkeypatch.setattr("services.audit.audit.record", _record)
    monkeypatch.setattr("knowledge.fact_store.iter_facts", _iter_facts)
    monkeypatch.setattr("knowledge.fact_store.load_fact", _load_fact)
    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: _factory)
    monkeypatch.setattr(knowledge_base, "get_knowledge_base", AsyncMock(return_value=seen.kb))
    connector_key_proposals.register_key_removal()
    return seen


async def _approve(world, approval) -> None:
    await ApprovalGateService(world.session).approve(
        approval.id, decided_by="alice", author_type="human", comment=None, decider_id=_DECIDER
    )


async def test_a_stored_key_is_proposed_by_its_source_and_nothing_is_removed(world) -> None:
    gate_id = await connector_key_proposals.propose_key_removal()

    (approval,) = _approvals(world.session)
    assert (str(approval.id), approval.status) == (gate_id, "pending")
    assert approval.requested_by_agent == connector_key_proposals.REQUESTED_BY
    assert approval_execution.action_needs_elevated_approver(connector_key_proposals.ACTION)  # so only admins see it
    sources = dict(approval.context["sources"])
    page = sources.pop("f-page")
    assert sources == {"f-file": "file_server: ops/backup.txt", "f-own": "a private entry"}
    assert page.startswith("web_crawler: https://") and "pw@" not in page and "\n" not in page
    assert "3 knowledge base entries" in approval.title and "ops/backup.txt" not in approval.title
    for text in (approval.title, approval.description, str(approval.context)):
        assert "PRIVATE" not in text and "secret-plan" not in text
    ((operation, entry),) = world.audited
    assert (operation, entry["result"]) == ("knowledge.key_removal_proposed", "success")
    assert entry["durable"] is True and entry["details"] == {"approval_id": gate_id}
    assert set(world.facts) == set(_facts())
    world.kb.delete_fact.assert_not_awaited()


async def test_a_key_in_the_metadata_is_found_and_not_shown(world) -> None:
    mapped = {**_SHARED, "connector_type": "external_adapter", "source_id": "ext:notes:1"}
    world.facts.clear()
    world.facts["f-field"] = {"content": "notes", "metadata": {**mapped, "deploy": {"key": _KEY}}}
    world.facts["f-named"] = {"content": "notes", "metadata": {**mapped, "path": _KEY}}
    world.facts["f-none"] = {"content": "notes", "metadata": {**mapped, "title": "How to make a key"}}

    await connector_key_proposals.propose_key_removal()

    (approval,) = _approvals(world.session)
    assert approval.context["sources"] == dict.fromkeys(("f-field", "f-named"), "external_adapter: ext:notes:1")
    assert "PRIVATE" not in approval.description
    await _approve(world, approval)
    assert set(world.facts) == {"f-none"}


async def test_only_what_came_from_a_connector_is_looked_at(world) -> None:
    await connector_key_proposals.find_connector_keys()

    (clause,) = world.where
    compiled = clause.compile(dialect=postgresql.dialect())
    assert set(compiled.params.values()) == {"source_type", "connector", "source_connector_id"}


async def test_without_a_stored_key_nothing_is_proposed(world) -> None:
    for fact_id in ("f-file", "f-page", "f-own"):
        world.facts.pop(fact_id)

    assert await connector_key_proposals.propose_key_removal() is None
    assert (_approvals(world.session), world.audited) == ([], [])


async def test_the_next_start_proposes_only_what_no_request_names(world) -> None:
    await connector_key_proposals.propose_key_removal()
    assert await connector_key_proposals.propose_key_removal() is None

    world.facts["f-new"] = {"content": _KEY, "metadata": {**_SHARED, "connector_type": "gdrive", "source_id": "g:1"}}
    await connector_key_proposals.propose_key_removal()

    assert [a.context["fact_ids"] for a in _approvals(world.session)] == [["f-file", "f-page", "f-own"], ["f-new"]]


async def test_a_request_that_was_not_created_is_not_reported_as_raised(world, monkeypatch) -> None:
    monkeypatch.setattr(connector_key_proposals, "create_proposal_or_none", AsyncMock(return_value=None))

    assert await connector_key_proposals.propose_key_removal() is None
    assert _approvals(world.session) == [] and set(world.facts) == set(_facts())


async def test_a_request_lists_a_bounded_number(world, monkeypatch) -> None:
    monkeypatch.setattr(connector_key_proposals, "_MAX_LISTED", 2)

    await connector_key_proposals.propose_key_removal()
    await connector_key_proposals.propose_key_removal()

    assert [len(a.context["fact_ids"]) for a in _approvals(world.session)] == [2, 1]


async def test_a_refused_request_keeps_everything_and_is_not_raised_again(world) -> None:
    await connector_key_proposals.propose_key_removal()
    (approval,) = _approvals(world.session)

    await ApprovalGateService(world.session).reject(approval.id, decided_by="alice", author_type="human", comment=None)

    operation, entry = world.audited[-1]
    assert (operation, entry["result"], entry["user_id"]) == ("knowledge.key_removal", "denied", "alice")
    assert entry["durable"] is True
    assert entry["details"] == {"approval_id": str(approval.id), "decision": "rejected"}
    assert set(world.facts) == set(_facts())
    assert await connector_key_proposals.propose_key_removal() is None


async def test_an_approved_request_removes_exactly_the_named_entries(world) -> None:
    await connector_key_proposals.propose_key_removal()
    (approval,) = _approvals(world.session)

    await _approve(world, approval)

    assert set(world.facts) == {"f-plain"}
    assert world.removed == ["f-file", "f-page", "f-own"]
    assert world.actor == str(_DECIDER)
    operation, entry = world.audited[-1]
    assert (operation, entry["result"], entry["user_id"]) == ("knowledge.key_removal", "success", "alice")
    assert await connector_key_proposals.propose_key_removal() is None


async def test_an_entry_that_kept_only_its_connectors_id_is_removed_too(world) -> None:
    world.facts["f-page"]["metadata"].pop("source_type")
    await connector_key_proposals.propose_key_removal()
    (approval,) = _approvals(world.session)

    await _approve(world, approval)

    assert set(world.facts) == {"f-plain"}


async def test_what_changed_since_the_request_stays(world) -> None:
    await connector_key_proposals.propose_key_removal()
    (approval,) = _approvals(world.session)
    world.facts["f-file"]["content"] = "the key is gone from this file"
    for key in ("source_type", "source_connector_id"):
        world.facts["f-page"]["metadata"].pop(key)

    await _approve(world, approval)

    assert set(world.facts) == {"f-file", "f-page", "f-plain"}
    entry = world.audited[-1][1]
    reason = entry["details"]["reason"]
    assert entry["result"] == "failed"
    assert "f-file: holds no private key any more" in reason and "f-page: no longer from a connector" in reason


async def test_an_entry_whose_removal_cannot_be_audited_stays(world) -> None:
    await connector_key_proposals.propose_key_removal()
    (approval,) = _approvals(world.session)
    world.audit_ok = False

    await _approve(world, approval)

    assert set(world.facts) == set(_facts())
    world.kb.delete_fact.assert_not_awaited()
