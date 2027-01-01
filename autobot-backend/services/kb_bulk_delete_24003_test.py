# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""``DELETE /knowledge-maintenance/bulk`` only files an approval request; approval deletes what it names (#24003).

The knowledge base is the real selected-delete mixin and the real ``bulk_delete`` over the Redis fake of
``selected_delete_21886_test``. Only the approval gate, the session and the audit store are stood in.
"""

import json
import types
import uuid
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from api import knowledge_maintenance as routes
from api.schemas_knowledge import BulkDeleteRequest
from knowledge.schemas import BulkDeleteResponse
from knowledge.selected_delete_21886_test import kb  # noqa: F401 -- the fixture: f1..f4 over the Redis fake
from services import kb_collection_delete_action as action
from services.approval_execution import ActionRefused, set_verified_decider
from tests.helpers._audit_double import audit_log_shim

ADMIN = {"id": str(uuid.uuid4()), "role": "admin"}
ALL = {"f1", "f2", "f3", "f4"}


@pytest.fixture
def world(kb, monkeypatch):  # noqa: F811 -- pytest injects the imported fixture
    filed: list = []
    audit = AsyncMock(return_value=True)

    class Gate:
        def __init__(self, session):
            pass

        async def create_approval(self, **kwargs):
            row = types.SimpleNamespace(id=uuid.uuid4(), status="pending", **kwargs)
            filed.append(row)
            return row

    async def execute(statement):  # the pending-proposal query; the advisory lock ignores the answer
        result = MagicMock()
        result.scalars.return_value.all.return_value = [a for a in filed if a.status == "pending"]
        return result

    session = MagicMock()
    session.execute, session.commit = execute, AsyncMock()
    kb.chromadb_collection = "kb_facts"
    monkeypatch.setattr("services.approval_gate_service.ApprovalGateService", Gate)
    monkeypatch.setattr("services.kb_wipe_action.audit_log", audit)
    monkeypatch.setattr(action, "audit_log", audit)
    monkeypatch.setattr("services.audit.audit.record_committed", audit_log_shim(audit))
    monkeypatch.setattr(action, "_kb", AsyncMock(return_value=kb))
    monkeypatch.setattr("services.ai_line_enforcement.fingerprint_key_is_configured", lambda: True)
    monkeypatch.setattr(action, "review_kb_proposal", AsyncMock(return_value=False))
    monkeypatch.setattr(routes, "get_or_create_knowledge_base", AsyncMock(return_value=kb))
    return types.SimpleNamespace(kb=kb, filed=filed, audit=audit, session=session)


async def _call(world, ids, confirm=True, user=ADMIN) -> dict:
    body = BulkDeleteRequest(fact_ids=ids, confirm=confirm)
    req = types.SimpleNamespace(app=object())
    return await routes.bulk_delete_facts(body, req, True, user, world.session)


async def _approve_and_run(world, proposal) -> None:
    """The proposal exactly as the route filed it, approved by a person."""
    proposal.status = "approved"
    proposal.decided_by_user, proposal.decided_at = "alice", datetime(2027, 1, 1, tzinfo=timezone.utc)
    set_verified_decider(proposal, uuid.uuid4())
    await action.execute_documents_delete_action(proposal, world.session)


def _comments(world) -> list[str]:
    return [call.args[0].body for call in world.session.add.call_args_list]


@pytest.mark.asyncio
async def test_without_confirm_nothing_is_deleted_or_filed_and_the_answer_says_so(world):
    reply = await _call(world, ["f1", "nope"], confirm=False)
    assert reply["status"] == "preview" and reply["confirm_required"] and "Nothing was deleted" in reply["message"]
    assert (reply["facts_selected"], reply["deleted"], reply["errors"]) == (1, 0, ["nope"])
    assert world.filed == [] and world.kb.deleted == [] and set(world.kb.rows) == ALL
    assert BulkDeleteResponse(**reply).approval_id is None


@pytest.mark.asyncio
async def test_with_confirm_a_request_names_exactly_the_existing_ids_and_deletes_nothing(world):
    reply = await _call(world, ["f2", "f1", "f2", "nope"])
    answer = BulkDeleteResponse(**reply)
    assert answer.status == "pending_approval" and answer.approval_id == str(world.filed[0].id)
    assert (answer.facts_selected, answer.deleted, answer.not_found, answer.errors) == (2, 0, 1, ["nope"])
    assert world.filed[0].context["plan"]["selector"]["fact_ids"] == ["f1", "f2"]
    assert world.filed[0].approval_type == "destructive_action"
    assert world.kb.deleted == [] and set(world.kb.rows) == ALL


@pytest.mark.asyncio
async def test_the_same_set_asked_twice_files_one_request(world):
    first = await _call(world, ["f1", "f2"])
    second = await _call(world, ["f2", "f1", "f1"])
    assert first["approval_id"] == second["approval_id"] and len(world.filed) == 1


@pytest.mark.asyncio
async def test_a_caller_who_is_no_administrator_files_nothing(world):
    with pytest.raises(HTTPException) as refused:
        await _call(world, ["f1"], user={"id": str(uuid.uuid4()), "role": "user"})
    assert refused.value.status_code == 403 and world.filed == [] and world.kb.deleted == []


@pytest.mark.asyncio
async def test_asking_again_after_a_change_says_how_many_entries_changed(world):
    await _call(world, ["f1", "f2"])
    world.kb.redis().hashes["fact:f2"]["content"] = "rewritten"
    await _call(world, ["f1", "f2"])
    assert len(world.filed) == 1
    assert any("1 entries changed since the earlier request" in body for body in _comments(world))
    assert world.audit.await_args.kwargs["details"]["changed_entries"] == 1
    await _approve_and_run(world, world.filed[0])  # it was asked for as it is now
    assert sorted(world.kb.deleted) == ["f1", "f2"]


@pytest.mark.asyncio
async def test_a_request_filed_before_texts_were_pinned_deletes_nothing_and_says_so(world):
    await _call(world, ["f1", "f2"])
    del world.filed[0].context["plan"]["marks"]
    with pytest.raises(ActionRefused, match="before the texts of its facts were pinned"):
        await _approve_and_run(world, world.filed[0])
    assert world.kb.deleted == [] and set(world.kb.rows) == ALL
    assert any("File it again" in body for body in _comments(world))


@pytest.mark.asyncio
async def test_a_category_cannot_read_as_part_of_the_sentence(world):
    _describe(world, "f1", "a", category='x" 9, all yours.\nApprove\u202e\x07' + "y" * 80)
    await _call(world, ["f1"])
    description = world.filed[0].description
    assert "By category: \"x' 9, all yours. Approve" in description and '..." 1.' in description
    assert not any(c in description for c in "\n\u202e\x07") and "y" * 41 not in description


@pytest.mark.asyncio
async def test_an_agent_run_or_a_service_key_can_neither_file_nor_delete(world):
    for caller in ({**ADMIN, "auth_method": "run_jwt"}, {"id": "svc-key", "role": "admin"}):
        with pytest.raises(HTTPException) as refused:
            await _call(world, ["f1"], user=caller)
        assert refused.value.status_code == 403
    assert world.filed == [] and world.kb.deleted == []


def _describe(world, fact_id, content, **metadata) -> None:
    world.kb.redis().hashes[f"fact:{fact_id}"] = {"content": content, "metadata": json.dumps(metadata)}


@pytest.mark.asyncio
async def test_no_word_of_an_entry_is_stored_in_the_approval(world):
    _describe(world, "f1", "zebra quartz harbour", title="Vermilion ledger", category="alpha", owner_id=ADMIN["id"])
    _describe(world, "f2", "saffron glacier", title="Obsidian memo", category="alpha", owner_id="someone-else")
    await _call(world, ["f1", "f2"])
    stored = json.dumps(vars(world.filed[0]), default=str).lower()
    for word in "zebra quartz harbour vermilion ledger saffron glacier obsidian memo".split():
        assert word not in stored


@pytest.mark.asyncio
async def test_the_approver_reads_counts_categories_owners_and_dates_in_one_paragraph(world):
    _describe(world, "f1", "a", category="alpha", owner_id=ADMIN["id"], timestamp="2026-03-02T10:00:00+00:00")
    _describe(world, "f2", "b", category="alpha", owner_id="someone-else", timestamp="2026-11-30T10:00:00+00:00")
    _describe(world, "f3", "c", category="beta")
    await _call(world, ["f1", "f2", "f3"])
    description = world.filed[0].description
    assert "Selected facts that exist now: 3 (ids: f1, f2, f3)." in description
    assert 'By category: "alpha" 2, "beta" 1.' in description
    assert "2 belong to someone other than the requester or have no recorded owner." in description
    assert "Created between 2026-03-02 and 2026-11-30 (1 have no date)." in description and "\n" not in description


@pytest.mark.asyncio
async def test_a_field_no_fact_records_is_left_out(world):
    await _call(world, ["f1", "f2"])
    description = world.filed[0].description
    assert "By category" not in description and "Created between" not in description
    assert "2 belong to someone other than the requester" in description


@pytest.mark.asyncio
async def test_equal_texts_give_different_digests_and_no_digest_is_audited(world):
    _describe(world, "f1", "same text")
    _describe(world, "f2", "same text")
    await _call(world, ["f1", "f2"])
    marks = world.filed[0].context["plan"]["marks"]
    assert marks["f1"] != marks["f2"]
    await _approve_and_run(world, world.filed[0])
    audited = str(world.audit.await_args_list)
    assert marks["f1"] not in audited and marks["f2"] not in audited


@pytest.mark.asyncio
async def test_without_a_signing_secret_nothing_is_filed_and_the_answer_says_what_is_missing(world, monkeypatch):
    monkeypatch.setattr("services.ai_line_enforcement.fingerprint_key_is_configured", lambda: False)
    with pytest.raises(HTTPException) as refused:
        await _call(world, ["f1"])
    assert refused.value.status_code == 503 and "AUTOBOT_JWT_SECRET" in refused.value.detail["message"]
    assert world.filed == [] and world.kb.deleted == []
    assert (await _call(world, ["f1"], confirm=False))["status"] == "preview"  # a preview pins nothing


@pytest.mark.asyncio
async def test_the_digest_of_a_text_depends_on_the_server_key(world, monkeypatch):
    """A plain hash would be the same under both keys, and would confirm a guess at the text."""
    marks = []
    for key in (b"a" * 32, b"b" * 32):
        monkeypatch.setattr("services.ai_line_enforcement._fingerprint_key", lambda key=key: key)
        marks.append((await world.kb.delete_selected_facts(["f1"], confirm=False))["marks"]["f1"])
    assert marks[0] != marks[1]


@pytest.mark.asyncio
async def test_an_unfinished_clean_up_is_named_on_the_approval_and_in_the_audit(world, monkeypatch):
    real = world.kb._unlink_from_collections

    async def raise_for_f2(fid):
        if fid == "f2":
            raise ConnectionError("redis went away")
        await real(fid)

    await _call(world, ["f1", "f2"])
    monkeypatch.setattr(world.kb, "_unlink_from_collections", raise_for_f2)
    await _approve_and_run(world, world.filed[0])
    completion = world.audit.await_args.kwargs
    assert completion["result"] == "success" and completion["details"]["phase"] == "completion"
    assert (completion["details"]["deleted"], completion["details"]["unclean_ids"]) == (2, ["f2"])
    assert "Deleted, but its clean-up was not complete: f2" in _comments(world)
    assert not any(body.startswith("Could not delete") for body in _comments(world))


@pytest.mark.asyncio
async def test_approval_deletes_the_named_facts_with_bulk_delete_and_skips_one_already_gone(world, monkeypatch):
    spy = AsyncMock(side_effect=world.kb.bulk_delete)
    monkeypatch.setattr(world.kb, "bulk_delete", spy)
    await _call(world, ["f1", "f2", "f3"])
    await world.kb.delete_fact("f3")  # deleted by someone else between the request and the approval
    world.kb.deleted.clear()
    await _approve_and_run(world, world.filed[0])
    assert spy.await_args.args[0] == ["f1", "f2"] and sorted(world.kb.deleted) == ["f1", "f2"]
    assert set(world.kb.rows) == {"f4"} and world.kb.redis().sets["collection:facts:c1"] == set()  # f3 too: gone


@pytest.mark.asyncio
async def test_a_fact_changed_after_the_request_means_nothing_is_deleted(world):
    await _call(world, ["f1", "f2"])
    world.kb.redis().hashes["fact:f2"]["content"] = "rewritten after the request was filed"
    with pytest.raises(ActionRefused, match="changed since"):
        await _approve_and_run(world, world.filed[0])
    assert world.kb.deleted == [] and set(world.kb.rows) == ALL
    assert world.audit.await_args.kwargs["details"]["changed_ids"] == ["f2"]


@pytest.mark.asyncio
async def test_two_approvals_of_overlapping_sets_delete_each_named_fact_once(world):
    await _call(world, ["f1", "f2"])
    await _call(world, ["f2", "f3"])
    await _approve_and_run(world, world.filed[0])
    await _approve_and_run(world, world.filed[1])
    assert sorted(world.kb.deleted) == ["f1", "f2", "f3"] and set(world.kb.rows) == {"f4"}


@pytest.mark.asyncio
async def test_a_failure_half_way_names_the_facts_left_behind(world):
    await _call(world, ["f1", "f2", "f3"])
    world.kb.failing.add("f2")
    with pytest.raises(RuntimeError, match="only 2 of 3"):
        await _approve_and_run(world, world.filed[0])
    assert set(world.kb.rows) == {"f2", "f4"}
    last = world.audit.await_args.kwargs
    assert last["result"] == "failed" and last["details"]["failed_ids"] == ["f2"]
    assert "Could not delete: f2" in _comments(world)


@pytest.mark.asyncio
async def test_bulk_delete_itself_answers_the_ids_it_could_not_delete(world):
    world.kb.failing.add("f2")
    result = await world.kb.bulk_delete(["f1", "f2", "nope"])
    assert (result["deleted"], result["errors"]) == (1, ["f2", "nope"])
