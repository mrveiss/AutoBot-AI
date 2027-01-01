# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The collection and selected-facts routes only propose; approval deletes what is still as listed (#21383, #17038).

The proposals are filed by the real request functions and run by the real action, over the knowledge base of
``knowledge.selected_delete_support_test``: its deletes are the real ones, its stores are in memory.
"""

import json
import types
import uuid
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from api import knowledge_collections as routes
from knowledge.selected_delete_support_test import KnowledgeBase
from services import kb_collection_delete_action as action
from services import kb_collection_delete_request as request
from services.approval_execution import (
    ActionRefused,
    set_verified_decider,
)
from services.approval_record_fields import payload_hash_of
from services.kb_wipe_action import refresh_pending_plan
from tests.helpers._audit_double import audit_log_shim

ADMIN = {"id": str(uuid.uuid4()), "role": "admin"}


ALL_FACTS = {"f1", "f2", "f3", "g1", "loose"}
COLLECTIONS = {"c1": {"f1", "f2", "f3"}, "c2": {"g1"}}


@pytest.fixture
def world(monkeypatch):
    events: list = []
    kb = KnowledgeBase(sorted(ALL_FACTS), COLLECTIONS, events)
    monkeypatch.setattr("knowledge.fact_store.load_fact", kb.load_fact)
    audit = AsyncMock(side_effect=lambda *a, **k: (events.append(f"audit:{k['details'].get('phase')}") or True))
    created: dict = {}

    class Gate:
        def __init__(self, session):
            pass

        async def create_approval(self, **kwargs):
            created.update(kwargs)
            return types.SimpleNamespace(id=uuid.uuid4(), status="pending")

    monkeypatch.setattr("services.approval_gate_service.ApprovalGateService", Gate)
    monkeypatch.setattr(action, "_pending_proposal", AsyncMock(return_value=None))
    monkeypatch.setattr(action, "audit_log", audit)
    monkeypatch.setattr("services.audit.audit.record_committed", audit_log_shim(audit))  # attempt/outcome rows
    monkeypatch.setattr(action, "_kb", AsyncMock(return_value=kb))
    monkeypatch.setattr(action, "review_kb_proposal", AsyncMock(return_value=False))
    monkeypatch.setattr(routes, "get_or_create_knowledge_base", AsyncMock(return_value=kb))
    return types.SimpleNamespace(kb=kb, audit=audit, created=created, events=events)


def _session():
    session = MagicMock()
    session.execute = AsyncMock()
    session.commit = AsyncMock()
    return session


def _req():
    return types.SimpleNamespace(app=object())


def _approval(op, plan, status="approved"):
    """A decided proposal whose context went through the database, as JSON."""
    context = {"action": op.action, "channel": "api", "plan": plan}
    approval = types.SimpleNamespace(
        id=uuid.uuid4(),
        status=status,
        decided_by_user="alice",
        decided_at=datetime(2026, 11, 19, 9, 0, tzinfo=timezone.utc),
        requested_by_agent="kb-collection-delete:operator",
        context=json.loads(json.dumps(context)),
    )
    set_verified_decider(approval, uuid.uuid4())
    return approval


async def _asked(world, op, cid="c1", delete_facts=True):
    """The approval of a proposal that the real request function filed for a collection."""
    if op is action.DELETE:
        await request.request_collection_delete(world.kb, ADMIN, _session(), cid, delete_facts)
    else:
        await request.request_collection_bulk_delete(world.kb, ADMIN, _session(), cid)
    return _approval(op, world.created["context"]["plan"])


async def _selected(world, ids):
    """The approval of a proposal that the real request function filed for these facts."""
    await request.request_selected_facts_delete(world.kb, ADMIN, _session(), ids)
    return _approval(action.DOCUMENTS_DELETE, world.created["context"]["plan"])


def _comment(session) -> str:
    """What the action wrote on the approval."""
    return " ".join(call.args[0].body for call in session.add.call_args_list)


def _nothing_deleted(world) -> bool:
    return world.kb.deleted == [] and world.kb.facts == ALL_FACTS and world.kb.collections == COLLECTIONS


def _during_the_intent_entry(world, change) -> None:
    """Run *change* after the action's checks and before its delete."""
    real = world.audit.side_effect

    def audit(*args, **kwargs):
        if kwargs["details"].get("phase") == "intent":
            change()
        return real(*args, **kwargs)

    world.audit.side_effect = audit


async def _run(op, approval) -> str:
    """Run the approved action; returns what it wrote on the approval."""
    session = _session()
    await action.execute(op, approval, session)
    return _comment(session)


# -- the routes only propose -------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_delete_route_files_a_proposal_and_deletes_nothing(world):
    reply = await routes.delete_collection("c1", True, _req(), ADMIN, _session())
    assert reply["status"] == "pending_approval" and reply["approval_id"] and reply["facts_in_collection"] == 3
    assert _nothing_deleted(world)
    assert (
        world.created["approval_type"] == "destructive_action"
        and world.created["context"]["action"] == "kb_collection_delete"
    )
    plan = world.created["context"]["plan"]
    assert plan["selector"] == action.selector_for(action.DELETE, "c1", True)
    assert [entry[:2] for entry in plan["entries"]] == [["fact", "f1"], ["fact", "f2"], ["fact", "f3"]]


@pytest.mark.asyncio
async def test_bulk_delete_route_files_a_proposal_and_deletes_nothing(world):
    reply = await routes.bulk_delete_collection_facts("c1", True, _req(), ADMIN, _session())
    assert reply["status"] == "pending_approval" and reply["action"] == "kb_collection_bulk_delete"
    assert _nothing_deleted(world)
    prints = await world.kb.fact_fingerprints(["f1", "f2", "f3"])
    assert world.created["context"]["plan"] == {
        "selector": action.selector_for(action.BULK_DELETE, "c1"),
        "facts": 3,
        "remaining": 0,
        "entries": [["fact", ident, prints[ident]] for ident in ("f1", "f2", "f3")],
        "created_at": "t1",
        "name": "Name c1",
    }


@pytest.mark.asyncio
async def test_bulk_delete_without_confirm_is_a_preview_and_files_nothing(world):
    reply = await routes.bulk_delete_collection_facts("c1", False, _req(), ADMIN, _session())
    assert reply["status"] == "preview" and reply["facts_in_collection"] == 3 and reply["confirm_required"] is True
    assert _nothing_deleted(world) and world.created == {}


@pytest.mark.asyncio
async def test_an_unknown_collection_is_a_404_and_files_nothing(world):
    with pytest.raises(HTTPException) as refused:
        await routes.delete_collection("nope", False, _req(), ADMIN, _session())
    assert refused.value.status_code == 404 and world.created == {} and _nothing_deleted(world)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "caller",
    [
        {"id": str(uuid.uuid4()), "role": "user"},
        {"id": "svc-key", "role": "admin"},
        {"role": "admin"},
    ],
)
async def test_a_caller_that_is_not_an_admin_user_files_nothing(world, caller):
    with pytest.raises(HTTPException) as refused:
        await request.request_collection_bulk_delete(world.kb, caller, _session(), "c1")
    assert refused.value.status_code == 403 and world.created == {} and _nothing_deleted(world)


# -- approval deletes what is listed and still the same -----------------------------------------------------


@pytest.mark.asyncio
async def test_an_approved_collection_delete_removes_the_collection_and_its_facts_only(world):
    said = await _run(action.DELETE, await _asked(world, action.DELETE))
    assert sorted(world.kb.deleted) == ["f1", "f2", "f3"] and world.kb.facts == {"g1", "loose"}
    assert world.kb.collections == {"c2": {"g1"}} and "collection:facts:c1" not in world.kb.sets
    assert said == "Ran delete_collection: 3 facts deleted."


@pytest.mark.asyncio
async def test_an_approved_collection_delete_without_facts_keeps_the_facts(world):
    approval = await _asked(world, action.DELETE, delete_facts=False)
    assert "entries" not in approval.context["plan"] and approval.context["plan"]["facts"] == 3
    world.kb.write("f4", "f4")
    world.kb.add("c1", "f4")  # a fact that joined later does not matter: none is deleted
    await _run(action.DELETE, approval)
    assert world.kb.deleted == [] and world.kb.facts == ALL_FACTS | {"f4"} and world.kb.collections == {"c2": {"g1"}}


@pytest.mark.asyncio
async def test_an_approved_bulk_delete_removes_the_facts_and_keeps_the_collection(world):
    await _run(action.BULK_DELETE, await _asked(world, action.BULK_DELETE))
    assert world.kb.facts == {"g1", "loose"} and world.kb.collections == {"c1": set(), "c2": {"g1"}}
    assert world.kb.hashes["collection:c1"]["fact_count"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("op", (action.DELETE, action.BULK_DELETE))
async def test_a_fact_that_changed_stays_with_its_collection_and_is_named_on_the_approval(world, op):
    approval = await _asked(world, op)
    world.kb.write("f2", "edited after the request")
    said = await _run(op, approval)
    assert sorted(world.kb.deleted) == ["f1", "f3"] and world.kb.collections["c1"] == {"f2"}
    assert world.kb.sets["fact:collections:f2"] == {"c1"}
    assert "2 facts deleted" in said and "Left as they are: 1 (f2)" in said
    assert ("The collection stays: 1 facts are in it" in said) is (op is action.DELETE)
    assert world.audit.await_args.kwargs["details"]["left_ids"] == [["f2"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("op", (action.DELETE, action.BULK_DELETE))
async def test_a_fact_that_joined_after_the_checks_is_not_touched(world, op):
    approval = await _asked(world, op)

    def join():
        world.kb.write("f4", "f4")
        world.kb.add("c1", "f4")

    _during_the_intent_entry(world, join)
    await _run(op, approval)
    assert sorted(world.kb.deleted) == ["f1", "f2", "f3"] and "f4" in world.kb.facts
    assert world.kb.collections["c1"] == {"f4"} and world.kb.sets["fact:collections:f4"] == {"c1"}


@pytest.mark.asyncio
async def test_a_listed_fact_that_left_the_collection_is_not_deleted(world):
    approval = await _asked(world, action.DELETE)
    world.kb.sets["collection:facts:c1"].discard("f3")
    said = await _run(action.DELETE, approval)
    assert "f3" in world.kb.facts and "f3" not in world.kb.deleted and "Left as they are: 1 (f3)" in said
    assert "c1" not in world.kb.collections, "no fact is left in it"


@pytest.mark.asyncio
async def test_an_id_whose_fact_is_gone_does_not_keep_the_collection(world):
    world.kb.add("c1", "ghost")
    approval = await _asked(world, action.DELETE)
    assert approval.context["plan"]["facts"] == 3
    await _run(action.DELETE, approval)
    assert world.kb.collections == {"c2": {"g1"}}


@pytest.mark.asyncio
async def test_a_proposal_lists_up_to_the_limit_and_says_how_many_more_there_are(world, monkeypatch):
    monkeypatch.setattr("services.kb_listed_entries.PROPOSAL_MAX", 2)
    reply = await request.request_collection_delete(world.kb, ADMIN, _session(), "c1", True)
    plan = world.created["context"]["plan"]
    assert (plan["facts"], plan["remaining"], reply["facts_in_collection"]) == (2, 1, 3)
    assert "1 more facts" in reply["message"] and "1 more facts" in world.created["description"]
    said = await _run(action.DELETE, _approval(action.DELETE, plan))
    assert sorted(world.kb.deleted) == ["f1", "f2"] and world.kb.collections["c1"] == {"f3"}
    assert "The collection stays" in said


# -- a proposal without the list, or with another one ---------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("op", (action.DELETE, action.BULK_DELETE, action.DOCUMENTS_DELETE))
async def test_a_request_filed_before_requests_listed_their_facts_has_to_be_asked_for_again(world, op):
    approval = await (_selected(world, ["f1"]) if op is action.DOCUMENTS_DELETE else _asked(world, op))
    del approval.context["plan"]["entries"]  # what was filed before: ids or a collection, and a count
    session = _session()
    with pytest.raises(ActionRefused, match="Re-propose"):
        await action.execute(op, approval, session)
    assert _nothing_deleted(world) and world.events == ["audit:refused"]
    assert "Nothing was deleted" in _comment(session) and "Ask for the deletion again" in _comment(session)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "entries",
    [
        "f1",
        [["fact", "f1"]],
        [["tag", "f1", "x"]],
        [["fact", "f1", "x"], ["fact", "f1", "y"]],
        [["fact", "g1", "x"]],  # a fact that was not selected
    ],
)
async def test_a_list_this_module_does_not_build_is_refused(world, entries):
    approval = await _selected(world, ["f1"])
    approval.context["plan"]["entries"] = entries
    with pytest.raises(ActionRefused, match="does not build"):
        await _run(action.DOCUMENTS_DELETE, approval)
    assert _nothing_deleted(world)


# -- the selected-facts delete (#21886): by fact id, in no collection in particular ---------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("what", ["collection", "selected"])
async def test_a_delete_proposal_is_visible_to_admins_and_its_requester_only(world, what):
    user = {**ADMIN, "username": "operator"}
    if what == "collection":
        await routes.delete_collection("c1", True, _req(), user, _session())
    else:
        await request.request_selected_facts_delete(world.kb, user, _session(), ["loose"])
    filed = world.created
    assert (filed["source"], filed["risk_tier"], filed["owner_user"]) == ("knowledge_delete", "high", "operator")


@pytest.mark.asyncio
async def test_a_refreshed_sourced_proposal_hashes_what_it_shows_now(world, monkeypatch):
    monkeypatch.setattr("services.kb_wipe_action.audit_log", world.audit)
    old = {"action": "kb_collection_delete", "plan": {"facts": 1}}
    pending = types.SimpleNamespace(id=uuid.uuid4(), source="knowledge_delete", context=old, payload_hash="old")
    await refresh_pending_plan(
        _session(),
        pending,
        "second",
        {"facts": 2},
        what="the deletion",
        audit_action=action.DELETE.refresh_audit,
        count_labels={"facts": "facts"},
    )
    assert pending.payload_hash == payload_hash_of(pending.context)


@pytest.mark.asyncio
async def test_facts_in_no_collection_produce_a_proposal_scoped_to_exactly_those_ids(world):
    reply = await request.request_selected_facts_delete(world.kb, ADMIN, _session(), ["loose", "g1", "loose"])
    assert reply["status"] == "pending_approval" and reply["action"] == "kb_documents_delete"
    assert reply["facts_selected"] == 2
    plan = world.created["context"]["plan"]
    assert plan["selector"] == {"operation": "delete_selected_facts", "fact_ids": ["g1", "loose"]}
    assert plan["facts"] == 2 and [entry[1] for entry in plan["entries"]] == ["g1", "loose"]
    desc = world.created["description"]
    assert "from every collection it belongs to" in desc and "g1, loose" in desc
    assert _nothing_deleted(world)


@pytest.mark.asyncio
async def test_a_selection_of_facts_that_are_all_gone_is_409_with_a_distinct_code(world):
    with pytest.raises(HTTPException) as gone:
        await request.request_selected_facts_delete(world.kb, ADMIN, _session(), ["nope"])
    assert gone.value.status_code == 409 and gone.value.detail["code"] == "selected_facts_gone"
    assert world.created == {}


@pytest.mark.asyncio
async def test_a_malformed_fact_id_is_400_and_a_service_key_or_non_admin_is_403(world):
    cases = [(ADMIN, ["f1", "../x"], 400), ({"id": "svc-key", "role": "admin"}, ["f1"], 403)]
    cases.append(({"id": str(uuid.uuid4()), "role": "user"}, ["f1"], 403))
    for caller, ids, code in cases:
        with pytest.raises(HTTPException) as refused:
            await request.request_selected_facts_delete(world.kb, caller, _session(), ids)
        assert refused.value.status_code == code
    assert world.created == {}


@pytest.mark.asyncio
async def test_an_approved_selected_delete_removes_exactly_the_selected_facts_from_every_collection(world):
    await _run(action.DOCUMENTS_DELETE, await _selected(world, ["f1", "loose"]))
    assert sorted(world.kb.deleted) == ["f1", "loose"]
    assert world.kb.facts == {"f2", "f3", "g1"} and world.kb.collections == {"c1": {"f2", "f3"}, "c2": {"g1"}}
    assert world.events == ["audit:intent", "delete", "delete", "audit:completion"]


@pytest.mark.asyncio
async def test_a_selected_fact_that_changed_or_is_gone_is_left_and_named(world):
    approval = await _selected(world, ["f1", "f2", "loose"])
    world.kb.write("f1", "edited after the request")
    del world.kb.rows["loose"], world.kb.hashes["fact:loose"]
    said = await _run(action.DOCUMENTS_DELETE, approval)
    assert world.kb.deleted == ["f2"] and "f1" in world.kb.facts
    assert world.kb.collections["c1"] == {"f1", "f3"} and world.kb.sets["fact:collections:f1"] == {"c1"}
    assert "1 facts deleted" in said and "Left as they are: 2 (f1, loose)" in said


@pytest.mark.asyncio
async def test_a_failed_delete_is_reported_by_id_and_keeps_the_membership(world):
    approval = await _selected(world, ["f1", "loose"])
    world.kb.failing.add("f1")
    with pytest.raises(RuntimeError, match="only 1 of 2"):
        await _run(action.DOCUMENTS_DELETE, approval)
    last = world.audit.await_args.kwargs
    assert last["result"] == "failed" and last["details"]["failed_ids"] == [["f1"]]
    assert last["details"]["deleted_ids"] == [["loose"]] and "f1" in world.kb.collections["c1"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "selector",
    [
        {"operation": "delete_selected_facts", "fact_ids": []},
        {"operation": "delete_selected_facts", "fact_ids": ["loose", "f1"]},
        {"operation": "delete_selected_facts", "fact_ids": ["f1", "../x"]},
        {"operation": "delete_selected_facts", "fact_ids": "f1"},
        {"operation": "delete_selected_facts", "fact_ids": ["f1"], "collection_id": "c1"},
    ],
)
async def test_a_selected_delete_refuses_a_selector_this_module_does_not_build(world, selector):
    with pytest.raises(ActionRefused, match="different selector"):
        await _run(action.DOCUMENTS_DELETE, _approval(action.DOCUMENTS_DELETE, {"selector": selector, "entries": []}))
    assert _nothing_deleted(world)


# -- the audit is durable, intent first ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_audit_is_durable_and_the_intent_entry_precedes_the_delete(world):
    await _run(action.BULK_DELETE, await _asked(world, action.BULK_DELETE, "c2"))
    assert world.events == ["audit:intent", "delete", "audit:completion"]
    assert all(call.kwargs["durable"] is True for call in world.audit.await_args_list)
    intent = world.audit.await_args_list[0].kwargs["details"]
    assert intent["selector"]["collection_id"] == "c2" and intent["ids"] == [["g1"]]


@pytest.mark.asyncio
async def test_no_committed_intent_entry_means_nothing_is_deleted(world):
    approval = await _asked(world, action.DELETE)
    world.audit.side_effect = None
    world.audit.return_value = False
    with pytest.raises(RuntimeError, match="nothing was deleted"):
        await _run(action.DELETE, approval)
    assert _nothing_deleted(world)


@pytest.mark.asyncio
async def test_a_failed_delete_is_audited_as_failed(world, monkeypatch):
    approval = await _asked(world, action.DELETE)
    refused = AsyncMock(return_value={"success": False, "message": "boom"})
    monkeypatch.setattr(world.kb, "delete_collection", refused)
    with pytest.raises(RuntimeError, match="refused the deletion"):
        await _run(action.DELETE, approval)
    last = world.audit.await_args.kwargs
    assert last["result"] == "failed" and last["details"]["phase"] == "failure"


# -- the executor does not trust the proposal's scope ---------------------------------------------------------


@pytest.mark.asyncio
async def test_a_pending_or_other_action_approval_is_refused(world):
    approval = await _asked(world, action.DELETE)
    with pytest.raises(ValueError, match="refused"):
        await _run(action.BULK_DELETE, approval)
    approval.status = "pending"
    with pytest.raises(ValueError, match="refused"):
        await _run(action.DELETE, approval)
    assert _nothing_deleted(world)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "selector",
    [
        {
            "operation": "delete_collection",
            "collection_id": "c1",
            "delete_facts": True,
            "fact_ids": ["g1"],
        },
        {
            "operation": "delete_collection",
            "collection_id": "../c1",
            "delete_facts": True,
        },
        {
            "operation": "bulk_delete_collection_facts",
            "collection_id": "c1",
            "delete_facts": True,
        },
        {"operation": "delete_collection", "collection_id": "c1"},
        {"operation": "flushdb", "collection_id": "c1"},
    ],
)
async def test_a_selector_the_code_does_not_build_is_refused(world, selector):
    with pytest.raises(ActionRefused, match="different selector"):
        await _run(action.DELETE, _approval(action.DELETE, {"selector": selector, "entries": []}))
    assert _nothing_deleted(world)


# -- identity; the display name -------------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("op", (action.DELETE, action.BULK_DELETE))  # the selected-facts op has no collection identity
async def test_a_collection_recreated_under_the_same_id_is_refused(world, op):
    approval = await _asked(world, op)
    world.kb.hashes["collection:c1"]["created_at"] = "t-later"  # deleted and re-created after the approval
    with pytest.raises(ActionRefused, match="changed since it was approved"):
        await _run(op, approval)
    refusal = world.audit.await_args.kwargs["details"]
    assert _nothing_deleted(world) and refusal["phase"] == "refused" and refusal["found_created_at"] == "t-later"


@pytest.mark.asyncio
async def test_a_plan_without_the_identity_marker_is_refused(world):
    approval = await _asked(world, action.BULK_DELETE)
    approval.context["plan"]["created_at"] = None
    with pytest.raises(ActionRefused, match="changed since it was approved"):
        await _run(action.BULK_DELETE, approval)
    assert _nothing_deleted(world)


@pytest.mark.asyncio
@pytest.mark.parametrize("op", (action.DELETE, action.BULK_DELETE))  # the selected-facts op has no collection identity
async def test_a_collection_recreated_during_the_intent_audit_is_not_deleted(world, op):
    approval = await _asked(world, op)
    record = world.kb.hashes["collection:c1"]
    _during_the_intent_entry(world, lambda: record.update(created_at="t-later"))  # after the identity check
    with pytest.raises(RuntimeError, match="refused the deletion"):
        await _run(op, approval)
    assert _nothing_deleted(world)


@pytest.mark.asyncio
async def test_the_name_is_display_only_and_never_part_of_the_scope(world):
    approval = await _asked(world, action.DELETE, delete_facts=False)
    plan = approval.context["plan"]
    assert plan["name"] == "Name c1" and "name" not in plan["selector"]
    plan["name"] = "Another name"  # a different display name changes nothing
    await _run(action.DELETE, approval)
    assert world.kb.collections == {"c2": {"g1"}}


# -- a store failure is not "not found" -------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_store_failure_is_raised_and_only_a_missing_collection_is_none(world, monkeypatch):
    unavailable = AsyncMock(return_value={"success": False, "message": "Redis not available"})
    monkeypatch.setattr(world.kb, "get_collection", unavailable)
    with pytest.raises(RuntimeError, match="could not read the collection"):
        await action.collection_state(world.kb, "c1")
    with pytest.raises(Exception):
        await routes.delete_collection("c1", False, _req(), ADMIN, _session())
    assert world.created == {}
    assert await action.collection_state(KnowledgeBase([], {}), "nope") is None


@pytest.mark.asyncio
async def test_an_error_whose_text_merely_says_not_found_still_raises(world, monkeypatch):
    lookalike = AsyncMock(return_value={"success": False, "message": "Redis host not found: the store is down"})
    monkeypatch.setattr(world.kb, "get_collection", lookalike)
    with pytest.raises(RuntimeError, match="could not read the collection"):
        await action.collection_state(world.kb, "c1")
