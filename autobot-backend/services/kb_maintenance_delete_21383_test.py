# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Maintenance routes only propose; approval removes exactly what was proposed and is still so (#21383, #17038).

Fakes only: no real Redis, knowledge base or database is touched.
"""

# flake8: noqa: F811 -- the imported fixture is re-bound as a parameter
import json
import os
import types
import uuid
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from api import knowledge_maintenance as routes
from api.schemas_knowledge import BulkDeleteRequest
from chat_history.gone_chats import readable_chats
from knowledge.fact_delete import FACT_NOT_FOUND
from services import kb_maintenance_delete_action as action
from services.approval_execution import ActionRefused
from services.kb_maintenance_delete_support_test import world  # noqa: F401 -- fixture
from services.kb_maintenance_delete_support_test import (
    PROPOSED,
    ROUTES,
    approved_proposal,
    call_route,
    propose,
    route_request,
    route_session,
    stored_fact,
    untouched,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", sorted(ROUTES))
async def test_a_route_files_a_proposal_and_removes_nothing(world, operation):
    plan = await propose(world, operation)

    assert [ident for _, ident, _ in plan["entries"]] == PROPOSED[operation]
    assert world.created[-1]["approval_type"] == "destructive_action"
    assert untouched(world.kb) and not world.kb.redis_client.delete.called


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", sorted(ROUTES))
async def test_an_approved_proposal_removes_what_it_listed(world, operation):
    plan = await propose(world, operation)

    await action.execute_maintenance_delete(approved_proposal(plan), route_session())

    assert world.kb.removed == PROPOSED[operation]
    assert world.audit.await_count >= 2, "an intent and an outcome entry"


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", sorted(ROUTES))
async def test_a_service_key_can_neither_delete_nor_propose(world, operation):
    with pytest.raises(HTTPException) as refused:
        await ROUTES[operation]({"role": "admin", "username": "service"})

    assert refused.value.status_code == 403
    assert world.created == [] and untouched(world.kb)


@pytest.mark.asyncio
async def test_a_fact_changed_after_the_proposal_is_left_and_reported(world):
    plan = await propose(world, "orphans")
    world.kb.facts["lost"]["content"] = "edited since"
    session = route_session()

    await action.execute_maintenance_delete(approved_proposal(plan), session)

    assert untouched(world.kb)
    assert "Left as they are: 1 (lost)" in session.add.call_args.args[0].body


@pytest.mark.asyncio
async def test_a_chat_that_exists_again_keeps_its_facts(world):
    plan = await propose(world, "session_orphans")
    world.chats.session_exists.side_effect = lambda sid: True

    await action.execute_maintenance_delete(approved_proposal(plan), route_session())

    assert untouched(world.kb)


@pytest.mark.asyncio
async def test_a_chat_with_only_an_older_transcript_keeps_its_facts(world, monkeypatch):
    monkeypatch.setattr("chat_history.gone_chats.legacy_transcript_file", lambda chat_id: Path(chat_id))

    reply = await ROUTES["session_orphans"]()

    assert world.created == [] and reply["orphaned_count"] == 0


def _written_after_the_judgement(monkeypatch, write) -> None:
    """Run *write* when the entries were judged again and the delete has not started."""
    judge = action.find_candidates

    async def _judge(kb, selector):
        found = await judge(kb, selector)
        write()
        return found

    monkeypatch.setattr(action, "find_candidates", _judge)


@pytest.mark.asyncio
@pytest.mark.parametrize("store", ["hash", "row"])
@pytest.mark.parametrize("operation", sorted(ROUTES))
async def test_a_fact_written_after_the_judgement_is_left_and_reported(world, monkeypatch, operation, store):
    """A write stores the row first and the hash after it: either of them is enough to keep the fact."""
    plan = await propose(world, operation)
    ident = PROPOSED[operation][0]

    def _write():
        if store == "hash":
            world.kb.facts[ident]["content"] = "written now"
        else:
            world.kb.records[ident] = stored_fact(content="written now")

    _written_after_the_judgement(monkeypatch, _write)
    session = route_session()

    await action.execute_maintenance_delete(approved_proposal(plan), session)

    assert untouched(world.kb)
    assert f"Left as they are: 1 ({ident})" in session.add.call_args.args[0].body


@pytest.mark.asyncio
async def test_a_tag_that_a_fact_uses_again_is_left(world):
    world.kb.tags = ["stale"]
    plan = await propose(world, "cleanup")
    world.kb.redis_client.scard.return_value = 1

    await action.execute_maintenance_delete(approved_proposal(plan), route_session())

    assert world.kb.removed_tags == []


@pytest.mark.asyncio
async def test_an_important_fact_is_not_proposed(world):
    world.kb.facts["lost"]["metadata"]["important"] = True

    reply = await ROUTES["session_orphans"]()

    assert world.created == [] and reply["preserved_count"] == 1


@pytest.mark.asyncio
async def test_an_entry_added_after_the_proposal_is_not_touched(world):
    plan = await propose(world, "cleanup")
    world.kb.facts["later"] = stored_fact(content="", title="later")

    await action.execute_maintenance_delete(approved_proposal(plan), route_session())

    assert world.kb.removed == ["blank"] and "later" in world.kb.facts


@pytest.mark.asyncio
async def test_orphaned_tags_and_broken_metadata_wait_for_the_approval_too(world):
    world.kb.tags = ["stale"]
    world.kb.facts["broken"] = {"content": "x", "metadata": "{bad"}
    world.kb.records["broken"] = stored_fact(content="x", title="kept title", owner_id="u1")

    plan = await propose(world, "cleanup")
    assert untouched(world.kb)
    await action.execute_maintenance_delete(approved_proposal(plan), route_session())

    assert (world.kb.rebuilt, world.kb.removed_tags) == (["broken"], ["stale"])
    rebuilt = world.kb.facts["broken"]
    assert json.loads(rebuilt["metadata"])["owner_id"] == "u1"
    assert rebuilt["timestamp"] == "2026-01-01T00:00:00+00:00", "the stored time is not moved to now"


@pytest.mark.asyncio
@pytest.mark.parametrize("breaks", ["rebuild", "tag"])
async def test_a_failure_part_way_still_names_what_was_deleted(world, breaks):
    world.kb.facts["broken"] = {"content": "x", "metadata": "{bad"}
    world.kb.records["broken"] = stored_fact(content="x")
    world.kb.tags = ["stale"] if breaks == "tag" else []
    plan = await propose(world, "cleanup")
    if breaks == "tag":
        world.kb.delete_tag_globally = AsyncMock(side_effect=ConnectionError("down"))
    else:
        world.kb.redis_client.hset.side_effect = ConnectionError("down")

    with pytest.raises(RuntimeError):
        await action.execute_maintenance_delete(approved_proposal(plan), route_session())

    done = ["blank"] if breaks == "rebuild" else ["blank", "broken"]
    assert f"'done_ids': [{done}]" in str(world.audit.await_args_list[-1])


@pytest.mark.asyncio
async def test_broken_metadata_without_a_durable_record_is_left_and_reported(world):
    world.kb.facts["broken"] = {"content": "x", "metadata": "{bad"}

    reply = await ROUTES["cleanup"]()

    assert [f["fact_id"] for f in reply["preserved_facts"]] == ["broken"]
    assert "broken" not in [ident for _, ident, _ in world.created[-1]["context"]["plan"]["entries"]]


@pytest.mark.asyncio
async def test_an_empty_hash_whose_record_holds_text_is_not_removed(world):
    world.kb.records["blank"] = stored_fact(content="still here")

    reply = await ROUTES["cleanup"]()

    assert world.created == [] and reply["preserved_count"] == 1


@pytest.mark.asyncio
async def test_a_waiting_proposal_is_answered_and_never_changed(world):
    plan = await propose(world, "duplicates")
    context = {"action": action.ACTION, "plan": plan}
    world.waiting.append(types.SimpleNamespace(id=uuid.uuid4(), status="revision_requested", context=context))
    world.kb.facts["third"] = stored_fact(title="same", stored="2026-03-01T00:00:00+00:00")
    before = json.dumps(plan)

    reply = await ROUTES["duplicates"]()

    assert reply["approval_id"] == str(world.waiting[0].id) and "decided first" in reply["message"]
    assert reply["differing_count"] == 1
    assert len(world.created) == 1 and json.dumps(world.waiting[0].context["plan"]) == before


@pytest.mark.asyncio
async def test_the_proposal_is_visible_to_admins_and_its_requester_only(world):
    await propose(world, "orphans")

    filed = world.created[-1]
    assert (filed["source"], filed["risk_tier"], filed["owner_user"]) == ("knowledge_delete", "high", "operator")


@pytest.mark.asyncio
async def test_the_audit_names_the_ids_it_deleted(world):
    plan = await propose(world, "orphans")

    await action.execute_maintenance_delete(approved_proposal(plan), route_session())

    recorded = [str(c) for c in world.audit.await_args_list]
    assert "'ids': [['lost']]" in recorded[0] and "'done_ids': [['lost']]" in recorded[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", sorted(ROUTES))
async def test_a_failed_read_is_an_error_never_nothing_to_remove(world, operation):
    plan = await propose(world, operation)
    filed = len(world.created)
    world.kb.redis_client.pipeline.side_effect = ConnectionError("down")

    with pytest.raises(ConnectionError):
        await action.execute_maintenance_delete(approved_proposal(plan), route_session())

    assert untouched(world.kb) and "'phase': 'scan'" in str(world.audit.await_args_list[-1])
    if operation == "cleanup":  # its report answers with an error status
        assert (await ROUTES[operation]())["status"] == "error"
    else:
        with pytest.raises(HTTPException):
            await ROUTES[operation]()
    assert len(world.created) == filed


@pytest.mark.asyncio
async def test_one_proposal_lists_at_most_the_cap_and_says_what_remains(world, monkeypatch):
    monkeypatch.setattr("services.kb_listed_entries.PROPOSAL_MAX", 1)
    world.kb.facts["lost2"] = stored_fact(title="z", file_path=str(world.tmp_path / "also-gone.txt"))

    reply = await ROUTES["orphans"]()

    assert (reply["proposed_count"], reply["remaining_count"]) == (1, 1)
    assert "1 more are not in this proposal" in world.created[-1]["description"]


@pytest.mark.asyncio
async def test_a_fact_someone_else_deleted_is_skipped_not_failed(world):
    plan = await propose(world, "orphans")
    world.kb.delete_fact = AsyncMock(return_value={"status": "error", "message": FACT_NOT_FOUND})
    session = route_session()

    await action.execute_maintenance_delete(approved_proposal(plan), session)

    assert "Left as they are: 1 (lost)" in session.add.call_args.args[0].body


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["none", "no_directory", "no_chat_file"])
async def test_no_chat_counts_as_deleted_when_the_chats_cannot_be_read(monkeypatch, tmp_path, case):
    (tmp_path / "notes.txt").write_text("x", encoding="utf-8")  # noqa: async_blocking_io -- a test fixture file
    directory = tmp_path / "absent" if case == "no_directory" else tmp_path
    monkeypatch.setattr(
        "utils.resource_factory.ResourceFactory.get_initialized_chat_history_manager",
        lambda: None if case == "none" else types.SimpleNamespace(chats_directory=lambda: str(directory)),
    )

    with pytest.raises(RuntimeError, match="no chat can be judged deleted"):
        await readable_chats()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "unserved", [{"is_active": False}, {"verification_status": "rejected"}, {"valid_until": "2020-01-01"}]
)
async def test_the_served_copy_is_kept_and_a_marked_one_never_proposed(world, unserved):
    later = "2026-03-01T00:00:00+00:00"
    world.kb.facts["first"] = stored_fact(title="same", **unserved)
    world.kb.facts["pinned"] = stored_fact(title="same", stored=later, important=True)

    plan = await propose(world, "duplicates")

    assert [ident for _, ident, _ in plan["entries"]] == ["first"], "'copy' is the oldest served one"


@pytest.mark.asyncio
async def test_a_group_with_no_served_copy_is_left(world):
    for ident in ("first", "copy"):
        world.kb.facts[ident]["metadata"]["is_active"] = False

    reply = await ROUTES["duplicates"]()

    assert world.created == [] and reply["total_duplicates"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("operation, found", [("orphans", "lost"), ("session_orphans", "lost"), ("duplicates", "copy")])
async def test_a_waiting_proposal_is_mentioned_when_nothing_is_found_now(world, operation, found):
    plan = await propose(world, operation)
    context = {"action": action.ACTION, "plan": plan}
    world.waiting.append(types.SimpleNamespace(id=uuid.uuid4(), status="pending", context=context))
    del world.kb.facts[found]
    world.chats.session_exists.reset_mock()

    reply = await ROUTES[operation]()

    assert reply["approval_id"] == str(world.waiting[0].id) and "decided first" in reply["message"]
    if operation == "session_orphans":
        assert world.chats.session_exists.await_count == 1, "one scan: the one chat left is asked for once"


@pytest.mark.asyncio
async def test_only_identical_copies_of_one_owner_are_duplicates(world):
    later = "2026-03-01T00:00:00+00:00"
    world.kb.facts["other_text"] = stored_fact(content="other", title="same", stored=later)
    world.kb.facts["other_owner"] = stored_fact(title="same", stored=later, owner_id="u2")
    world.kb.facts.update({f"untitled{i}": stored_fact(title="", stored=later) for i in range(2)})

    reply = await call_route(routes.deduplicate_facts, dry_run=False)

    entries = world.created[-1]["context"]["plan"]["entries"]
    assert [ident for _, ident, _ in entries] == ["copy"]
    assert reply["duplicates"][0]["kept_fact_id"] == "first" and reply["differing_content_count"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", sorted(ROUTES))
async def test_a_key_the_scan_returns_twice_is_one_entry(world, operation):
    """Redis may repeat a key within one SCAN page or in a later one: an entry is never its own duplicate."""
    keys = [f"fact:{ident}" for ident in world.kb.facts]
    world.kb.redis_client.scan.side_effect = lambda cursor, **kw: (0, keys) if cursor else (7, [*keys, keys[0]])
    world.kb.redis_client.scan_iter.side_effect = lambda match, count: [*keys, *keys] if match == "fact:*" else []

    plan = await propose(world, operation)

    assert [ident for _, ident, _ in plan["entries"]] == PROPOSED[operation]


@pytest.mark.asyncio
async def test_a_failed_delete_is_an_error_not_a_success(world):
    plan = await propose(world, "orphans")
    world.kb.delete_fact = AsyncMock(return_value={"status": "error", "message": "Knowledge operation failed"})

    with pytest.raises(RuntimeError, match="0 of 1"):
        await action.execute_maintenance_delete(approved_proposal(plan), route_session())


@pytest.mark.asyncio
async def test_a_selector_the_module_does_not_write_is_refused(world):
    plan = await propose(world, "orphans")
    plan["selector"] = {**plan["selector"], "all": True}

    with pytest.raises(ActionRefused):
        await action.execute_maintenance_delete(approved_proposal(plan), route_session())

    assert untouched(world.kb)


@pytest.mark.asyncio
async def test_bulk_delete_route_previews_then_proposes_and_never_deletes(world, monkeypatch):
    propose_selected = AsyncMock(return_value={"status": "pending_approval"})
    monkeypatch.setattr(routes, "request_selected_facts_delete", propose_selected)

    preview = await call_route(routes.bulk_delete_facts, request=BulkDeleteRequest(fact_ids=["lost", "kept"]))
    assert (preview["status"], preview["facts_selected"]) == ("preview", 2)
    propose_selected.assert_not_awaited()
    reply = await call_route(routes.bulk_delete_facts, request=BulkDeleteRequest(fact_ids=["lost"], confirm=True))

    assert reply["status"] == "pending_approval"
    assert propose_selected.await_args.args[3] == ["lost"]
    assert untouched(world.kb)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["folder_missing", "folder_empty", "denied"])
async def test_a_path_that_cannot_be_checked_is_not_gone(world, monkeypatch, case):
    (world.tmp_path / "empty").mkdir()
    paths = {
        "folder_missing": str(world.tmp_path / "unmounted" / "a.txt"),
        "folder_empty": str(world.tmp_path / "empty" / "a.txt"),
        "denied": str(world.tmp_path / "locked.txt"),
    }
    if case == "denied":
        real_stat = os.stat

        def _stat(path, *args, **kwargs):
            if str(path).endswith("locked.txt"):
                raise PermissionError("denied")
            return real_stat(path, *args, **kwargs)

        monkeypatch.setattr("knowledge.source_liveness.os.stat", _stat)
    world.kb.facts["lost"]["metadata"]["file_path"] = paths[case]

    preview = await call_route(routes.cleanup_orphaned_facts, dry_run=True)
    reply = await ROUTES["orphans"]()

    assert preview["not_checked_count"] == 1 and reply["not_checked_count"] == 1
    assert world.created == [] and untouched(world.kb)


@pytest.mark.asyncio
async def test_the_proposal_answer_counts_what_was_not_checked(world):
    world.kb.facts["away"] = stored_fact(title="z", file_path=str(world.tmp_path / "unmounted" / "z.txt"))

    reply = await ROUTES["orphans"]()

    assert (reply["proposed_count"], reply["not_checked_count"], reply["preserved_count"]) == (1, 1, 1)
    assert reply["preserved_facts"][0]["reason"].startswith("not checked")


@pytest.mark.asyncio
async def test_the_session_report_and_the_proposal_judge_alike(world):
    world.kb.facts["pinned"] = stored_fact(title="p", source_session_id="deleted-chat", important=True)

    report = await routes.find_session_orphan_facts(admin_check=True, req=route_request())
    preview = await call_route(routes.cleanup_session_orphan_facts, dry_run=True, preserve_important=True)
    await ROUTES["session_orphans"]()

    listed = [ident for _, ident, _ in world.created[-1]["context"]["plan"]["entries"]]
    assert sorted(f["fact_id"] for f in report["orphaned_facts"]) == ["lost", "pinned"]
    assert (preview["orphaned_count"], preview["preserved_count"], listed) == (2, 1, ["lost"])


def test_the_action_is_registered_server_only_and_admin_only():
    from services.approval_execution import _ADMIN_ONLY, _REGISTRY, _SERVER_ONLY

    action.register_maintenance_delete_action()

    assert action.ACTION in _REGISTRY and action.ACTION in _SERVER_ONLY and action.ACTION in _ADMIN_ONLY
