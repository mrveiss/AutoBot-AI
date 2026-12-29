# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Maintenance routes only propose; approval removes exactly what was proposed and is still so (#21383, #17038).

Fakes only: no real Redis, knowledge base or database is touched.
"""

import json
import types
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from api import knowledge_maintenance as routes
from api.schemas_knowledge import BulkDeleteRequest, CleanupRequest
from chat_history.gone_chats import judging_chat_manager
from knowledge.bulk import BulkOperationsMixin
from knowledge.fact_delete import FACT_NOT_FOUND
from knowledge.fact_projection import FactProjectionMixin
from knowledge.facts import FactsMixin
from services import kb_maintenance_candidates as candidates
from services import kb_maintenance_delete_action as action
from services.approval_execution import ActionRefused, set_verified_decider
from tests.helpers._audit_double import audit_log_shim

ADMIN = {"id": str(uuid.uuid4()), "role": "admin", "username": "operator"}


def _fact(content="text", title="t", stored="2026-01-01T00:00:00+00:00", **metadata):
    """A ``fact:<id>`` hash as ``knowledge/facts.py`` writes it: content, metadata and a timestamp."""
    metadata = {"category": "c", "title": title, "timestamp": stored, **metadata}
    return {"content": content, "timestamp": stored, "metadata": metadata}


def _pipeline(kb):
    """A Redis pipeline over the fake's data: each queued read is answered when the pipeline runs."""
    reads: list = []
    pipe = MagicMock()
    pipe.hmget.side_effect = lambda key, *names: reads.append(lambda: [kb.stored(key).get(n) for n in names])
    pipe.hget.side_effect = lambda key, name: reads.append(lambda: kb.stored(key).get(name))
    pipe.hgetall.side_effect = lambda key: reads.append(lambda: kb.stored(key))
    pipe.scard.side_effect = lambda key: reads.append(lambda: 0)
    pipe.execute.side_effect = lambda: [read() for read in reads]
    return pipe


class FakeKB(BulkOperationsMixin):
    """The real bulk delete and clean-up over facts in a dict; ``removed`` and ``rebuilt`` record every write."""

    chromadb_collection = "kb_facts"

    def __init__(self, facts: dict):
        self.facts, self.tags, self.records = facts, [], {}
        self.removed, self.rebuilt, self.removed_tags = [], [], []
        self.redis_client = MagicMock()
        self.redis_client.scan.side_effect = lambda cursor, **kw: (0, [f"fact:{i}" for i in self.facts])
        self.redis_client.scan_iter.side_effect = self._scan_iter
        self.redis_client.pipeline.side_effect = lambda: _pipeline(self)
        self.redis_client.hget.side_effect = lambda key, name: self.stored(key).get(name)
        self.redis_client.exists.return_value = 0
        self.redis_client.hset.side_effect = self._hset

    def _scan_iter(self, match, count):
        return [f"fact:{i}" for i in self.facts] if match == "fact:*" else [f"tag:{t}" for t in self.tags]

    def stored(self, key: str) -> dict:
        fact = self.facts.get(key.removeprefix("fact:"))
        if fact is None:
            return {}
        metadata = fact["metadata"]
        return {**fact, "metadata": metadata if isinstance(metadata, str) else json.dumps(metadata)}

    async def delete_tag_globally(self, tag):
        self.removed_tags.append(tag)
        return {"success": True}

    async def delete_fact(self, fact_id, *, _skip_bm25_refresh=False):
        if self.facts.pop(fact_id, None) is None:
            return {"status": "error", "message": FACT_NOT_FOUND}
        self.removed.append(fact_id)
        return {"status": "success"}

    #: The real projection of a durable row, over the fake Redis.
    serve_what_is_stored = FactProjectionMixin.serve_what_is_stored
    _project_fact_to_redis = FactsMixin._project_fact_to_redis
    ownership_manager = None

    def redis(self):
        return types.SimpleNamespace(hget=AsyncMock(return_value=None))

    def _hset(self, key, field=None, value=None, mapping=None):
        fact_id = key.removeprefix("fact:")
        self.rebuilt.extend([fact_id] if mapping else [])
        self.facts.setdefault(fact_id, {}).update(mapping or {field: value})

    async def delete_selected_facts(self, fact_ids, confirm=False, approved=None):
        assert confirm is False, "a route must not delete"
        return {"success": True, "facts_to_delete": len(set(fact_ids) & set(self.facts))}

    def _schedule_bm25_refresh(self):
        pass


@pytest.fixture
def world(monkeypatch, tmp_path):
    (tmp_path / "still-here.txt").write_text("x", encoding="utf-8")
    lost = str(tmp_path / "gone.txt")
    kb = FakeKB(
        {
            "lost": _fact(title="a", file_path=lost, source_session_id="deleted-chat"),
            "kept": _fact(title="b", source_session_id="live-chat"),
            "copy": _fact(title="same", stored="2026-02-01T00:00:00+00:00"),
            "first": _fact(title="same"),
            "blank": _fact(content=" ", title="blank"),
        }
    )
    chats = types.SimpleNamespace(session_exists=AsyncMock(side_effect=lambda sid: sid == "live-chat"))
    audit = AsyncMock(return_value=True)
    created: list = []
    waiting: list = []

    class Gate:
        def __init__(self, session):
            pass

        async def create_approval(self, **kwargs):
            created.append(kwargs)
            return types.SimpleNamespace(id=uuid.uuid4(), status="pending")

    async def _pending(session, name, same_scope=None, *, or_sent_back=False):
        return next((a for a in waiting if or_sent_back and same_scope(a.context)), None)

    async def _load(fact_id):
        return kb.records.get(fact_id)

    async def _recorded(fact_ids):
        return set(fact_ids) & set(kb.records)

    monkeypatch.setattr("services.approval_gate_service.ApprovalGateService", Gate)
    monkeypatch.setattr(action, "pending_approval", _pending)
    monkeypatch.setattr("knowledge.fact_store.load_fact", _load)
    monkeypatch.setattr("knowledge.fact_store.existing_fact_ids", _recorded)
    monkeypatch.setattr("services.audit.audit.record_committed", audit_log_shim(audit))
    monkeypatch.setattr(action, "_kb", AsyncMock(return_value=kb))
    monkeypatch.setattr(action, "review_kb_proposal", AsyncMock(return_value=False))
    monkeypatch.setattr(candidates, "judging_chat_manager", AsyncMock(return_value=chats))
    monkeypatch.setattr(routes, "get_or_create_knowledge_base", AsyncMock(return_value=kb))
    return types.SimpleNamespace(kb=kb, chats=chats, created=created, waiting=waiting, audit=audit, tmp_path=tmp_path)


def _session():
    session = MagicMock()
    session.execute = AsyncMock()
    session.commit = AsyncMock()
    return session


def _req():
    return types.SimpleNamespace(app=object())


def _call(route, user=ADMIN, **kwargs):
    return route(admin_check=True, req=_req(), current_user=user, session=_session(), **kwargs)


ROUTES = {
    "orphans": lambda user=ADMIN: _call(routes.cleanup_orphaned_facts, user, dry_run=False),
    "session_orphans": lambda user=ADMIN: _call(
        routes.cleanup_session_orphan_facts, user, dry_run=False, preserve_important=True
    ),
    "duplicates": lambda user=ADMIN: _call(routes.deduplicate_facts, user, dry_run=False),
    "cleanup": lambda user=ADMIN: _call(routes.cleanup_knowledge_base, user, request=CleanupRequest(dry_run=False)),
}
PROPOSED = {"orphans": ["lost"], "session_orphans": ["lost"], "duplicates": ["copy"], "cleanup": ["blank"]}


def _approval(plan):
    approval = types.SimpleNamespace(
        id=uuid.uuid4(),
        status="approved",
        decided_by_user="alice",
        decided_at=datetime(2026, 12, 29, 9, 0, tzinfo=timezone.utc),
        requested_by_agent="kb-maintenance:operator",
        context={"action": action.ACTION, "channel": "api", "plan": plan},
    )
    set_verified_decider(approval, uuid.uuid4())
    return approval


async def _propose(world, operation):
    reply = await ROUTES[operation]()
    assert reply["status"] == "pending_approval" and reply["approval_id"]
    return world.created[-1]["context"]["plan"]


def _untouched(kb) -> bool:
    return (kb.removed, kb.rebuilt, kb.removed_tags) == ([], [], [])


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", sorted(ROUTES))
async def test_a_route_files_a_proposal_and_removes_nothing(world, operation):
    plan = await _propose(world, operation)

    assert [ident for _, ident, _ in plan["entries"]] == PROPOSED[operation]
    assert world.created[-1]["approval_type"] == "destructive_action"
    assert _untouched(world.kb) and not world.kb.redis_client.delete.called


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", sorted(ROUTES))
async def test_an_approved_proposal_removes_what_it_listed(world, operation):
    plan = await _propose(world, operation)

    await action.execute_maintenance_delete(_approval(plan), _session())

    assert world.kb.removed == PROPOSED[operation]
    assert world.audit.await_count >= 2, "an intent and an outcome entry"


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", sorted(ROUTES))
async def test_a_service_key_can_neither_delete_nor_propose(world, operation):
    with pytest.raises(HTTPException) as refused:
        await ROUTES[operation]({"role": "admin", "username": "service"})

    assert refused.value.status_code == 403
    assert world.created == [] and _untouched(world.kb)


@pytest.mark.asyncio
async def test_a_fact_changed_after_the_proposal_is_left_and_reported(world):
    plan = await _propose(world, "orphans")
    world.kb.facts["lost"]["content"] = "edited since"
    session = _session()

    await action.execute_maintenance_delete(_approval(plan), session)

    assert _untouched(world.kb)
    assert "Left as they are: 1 (lost)" in session.add.call_args.args[0].body


@pytest.mark.asyncio
async def test_a_chat_that_exists_again_keeps_its_facts(world):
    plan = await _propose(world, "session_orphans")
    world.chats.session_exists.side_effect = lambda sid: True

    await action.execute_maintenance_delete(_approval(plan), _session())

    assert _untouched(world.kb)


@pytest.mark.asyncio
async def test_an_important_fact_is_not_proposed(world):
    world.kb.facts["lost"]["metadata"]["important"] = True

    reply = await ROUTES["session_orphans"]()

    assert world.created == [] and reply["preserved_count"] == 1


@pytest.mark.asyncio
async def test_an_entry_added_after_the_proposal_is_not_touched(world):
    plan = await _propose(world, "cleanup")
    world.kb.facts["later"] = _fact(content="", title="later")

    await action.execute_maintenance_delete(_approval(plan), _session())

    assert world.kb.removed == ["blank"] and "later" in world.kb.facts


@pytest.mark.asyncio
async def test_orphaned_tags_and_broken_metadata_wait_for_the_approval_too(world):
    world.kb.tags = ["stale"]
    world.kb.facts["broken"] = {"content": "x", "metadata": "{bad"}
    world.kb.records["broken"] = _fact(content="x", title="kept title", owner_id="u1")

    plan = await _propose(world, "cleanup")
    assert _untouched(world.kb)
    await action.execute_maintenance_delete(_approval(plan), _session())

    assert (world.kb.rebuilt, world.kb.removed_tags) == (["broken"], ["stale"])
    rebuilt = world.kb.facts["broken"]
    assert json.loads(rebuilt["metadata"])["owner_id"] == "u1"
    assert rebuilt["timestamp"] == "2026-01-01T00:00:00+00:00", "the stored time is not moved to now"


@pytest.mark.asyncio
@pytest.mark.parametrize("breaks", ["rebuild", "tag"])
async def test_a_failure_part_way_still_names_what_was_deleted(world, breaks):
    world.kb.facts["broken"] = {"content": "x", "metadata": "{bad"}
    world.kb.records["broken"] = _fact(content="x")
    world.kb.tags = ["stale"] if breaks == "tag" else []
    plan = await _propose(world, "cleanup")
    if breaks == "tag":
        world.kb.delete_tag_globally = AsyncMock(side_effect=ConnectionError("down"))
    else:
        world.kb.redis_client.hset.side_effect = ConnectionError("down")

    with pytest.raises(RuntimeError):
        await action.execute_maintenance_delete(_approval(plan), _session())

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
    world.kb.records["blank"] = _fact(content="still here")

    reply = await ROUTES["cleanup"]()

    assert world.created == [] and reply["preserved_count"] == 1


@pytest.mark.asyncio
async def test_a_waiting_proposal_is_answered_and_never_changed(world):
    plan = await _propose(world, "duplicates")
    context = {"action": action.ACTION, "plan": plan}
    world.waiting.append(types.SimpleNamespace(id=uuid.uuid4(), status="revision_requested", context=context))
    world.kb.facts["third"] = _fact(title="same", stored="2026-03-01T00:00:00+00:00")
    before = json.dumps(plan)

    reply = await ROUTES["duplicates"]()

    assert reply["approval_id"] == str(world.waiting[0].id) and "decided first" in reply["message"]
    assert reply["differing_count"] == 1
    assert len(world.created) == 1 and json.dumps(world.waiting[0].context["plan"]) == before


@pytest.mark.asyncio
async def test_the_proposal_is_visible_to_admins_and_its_requester_only(world):
    await _propose(world, "orphans")

    filed = world.created[-1]
    assert (filed["source"], filed["risk_tier"], filed["owner_user"]) == ("knowledge_delete", "high", "operator")


@pytest.mark.asyncio
async def test_the_audit_names_the_ids_it_deleted(world):
    plan = await _propose(world, "orphans")

    await action.execute_maintenance_delete(_approval(plan), _session())

    recorded = [str(c) for c in world.audit.await_args_list]
    assert "'ids': [['lost']]" in recorded[0] and "'done_ids': [['lost']]" in recorded[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", sorted(ROUTES))
async def test_a_failed_read_is_an_error_never_nothing_to_remove(world, operation):
    plan = await _propose(world, operation)
    filed = len(world.created)
    world.kb.redis_client.pipeline.side_effect = ConnectionError("down")

    with pytest.raises(ConnectionError):
        await action.execute_maintenance_delete(_approval(plan), _session())

    assert _untouched(world.kb) and "'phase': 'scan'" in str(world.audit.await_args_list[-1])
    if operation == "cleanup":  # its report answers with an error status
        assert (await ROUTES[operation]())["status"] == "error"
    else:
        with pytest.raises(HTTPException):
            await ROUTES[operation]()
    assert len(world.created) == filed


@pytest.mark.asyncio
async def test_one_proposal_lists_at_most_the_cap_and_says_what_remains(world, monkeypatch):
    monkeypatch.setattr(action, "PROPOSAL_MAX", 1)
    world.kb.facts["lost2"] = _fact(title="z", file_path=str(world.tmp_path / "also-gone.txt"))

    reply = await ROUTES["orphans"]()

    assert (reply["proposed_count"], reply["remaining_count"]) == (1, 1)
    assert "1 more are not in this proposal" in world.created[-1]["description"]


@pytest.mark.asyncio
async def test_a_fact_someone_else_deleted_is_skipped_not_failed(world):
    plan = await _propose(world, "orphans")
    world.kb.delete_fact = AsyncMock(return_value={"status": "error", "message": FACT_NOT_FOUND})
    session = _session()

    await action.execute_maintenance_delete(_approval(plan), session)

    assert "Left as they are: 1 (lost)" in session.add.call_args.args[0].body


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["none", "no_directory", "no_chat_file"])
async def test_no_chat_counts_as_deleted_when_the_chats_cannot_be_read(monkeypatch, tmp_path, case):
    (tmp_path / "notes.txt").write_text("x", encoding="utf-8")  # noqa: async_blocking_io -- a test fixture file
    directory = tmp_path / "absent" if case == "no_directory" else tmp_path
    monkeypatch.setattr(
        "utils.resource_factory.ResourceFactory.get_initialized_chat_history_manager",
        lambda: None if case == "none" else types.SimpleNamespace(_get_chats_directory=lambda: str(directory)),
    )

    with pytest.raises(RuntimeError, match="no chat can be judged deleted"):
        await judging_chat_manager()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "unserved", [{"is_active": False}, {"verification_status": "rejected"}, {"valid_until": "2020-01-01"}]
)
async def test_the_served_copy_is_kept_and_a_marked_one_never_proposed(world, unserved):
    later = "2026-03-01T00:00:00+00:00"
    world.kb.facts["first"] = _fact(title="same", **unserved)
    world.kb.facts["pinned"] = _fact(title="same", stored=later, important=True)

    plan = await _propose(world, "duplicates")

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
    plan = await _propose(world, operation)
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
    world.kb.facts["other_text"] = _fact(content="other", title="same", stored=later)
    world.kb.facts["other_owner"] = _fact(title="same", stored=later, owner_id="u2")
    world.kb.facts.update({f"untitled{i}": _fact(title="", stored=later) for i in range(2)})

    reply = await _call(routes.deduplicate_facts, dry_run=False)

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

    plan = await _propose(world, operation)

    assert [ident for _, ident, _ in plan["entries"]] == PROPOSED[operation]


@pytest.mark.asyncio
async def test_a_failed_delete_is_an_error_not_a_success(world):
    plan = await _propose(world, "orphans")
    world.kb.delete_fact = AsyncMock(return_value={"status": "error", "message": "Knowledge operation failed"})

    with pytest.raises(RuntimeError, match="0 of 1"):
        await action.execute_maintenance_delete(_approval(plan), _session())


@pytest.mark.asyncio
async def test_a_selector_the_module_does_not_write_is_refused(world):
    plan = await _propose(world, "orphans")
    plan["selector"] = {**plan["selector"], "all": True}

    with pytest.raises(ActionRefused):
        await action.execute_maintenance_delete(_approval(plan), _session())

    assert _untouched(world.kb)


@pytest.mark.asyncio
async def test_bulk_delete_route_previews_then_proposes_and_never_deletes(world, monkeypatch):
    propose_selected = AsyncMock(return_value={"status": "pending_approval"})
    monkeypatch.setattr(routes, "request_selected_facts_delete", propose_selected)

    preview = await _call(routes.bulk_delete_facts, request=BulkDeleteRequest(fact_ids=["lost", "kept"]))
    assert (preview["status"], preview["facts_selected"]) == ("preview", 2)
    propose_selected.assert_not_awaited()
    reply = await _call(routes.bulk_delete_facts, request=BulkDeleteRequest(fact_ids=["lost"], confirm=True))

    assert reply["status"] == "pending_approval"
    assert propose_selected.await_args.args[3] == ["lost"]
    assert _untouched(world.kb)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["relative", "folder_missing", "folder_empty", "denied"])
async def test_a_path_that_cannot_be_checked_is_not_gone(world, monkeypatch, case):
    (world.tmp_path / "empty").mkdir()
    paths = {
        "relative": "docs/gone.md",
        "folder_missing": str(world.tmp_path / "unmounted" / "a.txt"),
        "folder_empty": str(world.tmp_path / "empty" / "a.txt"),
        "denied": str(world.tmp_path / "locked.txt"),
    }
    if case == "denied":
        real_stat = Path.stat

        def _stat(self, *args, **kwargs):
            if self.name == "locked.txt":
                raise PermissionError("denied")
            return real_stat(self, *args, **kwargs)

        monkeypatch.setattr(Path, "stat", _stat)
    world.kb.facts["lost"]["metadata"]["file_path"] = paths[case]

    preview = await _call(routes.cleanup_orphaned_facts, dry_run=True)
    reply = await ROUTES["orphans"]()

    assert preview["not_checked_count"] == 1 and reply["not_checked_count"] == 1
    assert world.created == [] and _untouched(world.kb)


@pytest.mark.asyncio
async def test_the_proposal_answer_counts_what_was_not_checked(world):
    world.kb.facts["away"] = _fact(title="z", file_path=str(world.tmp_path / "unmounted" / "z.txt"))

    reply = await ROUTES["orphans"]()

    assert (reply["proposed_count"], reply["not_checked_count"], reply["preserved_count"]) == (1, 1, 1)
    assert reply["preserved_facts"][0]["reason"].startswith("not checked")


@pytest.mark.asyncio
async def test_the_session_report_and_the_proposal_judge_alike(world):
    world.kb.facts["pinned"] = _fact(title="p", source_session_id="deleted-chat", important=True)

    report = await routes.find_session_orphan_facts(admin_check=True, req=_req())
    preview = await _call(routes.cleanup_session_orphan_facts, dry_run=True, preserve_important=True)
    await ROUTES["session_orphans"]()

    listed = [ident for _, ident, _ in world.created[-1]["context"]["plan"]["entries"]]
    assert sorted(f["fact_id"] for f in report["orphaned_facts"]) == ["lost", "pinned"]
    assert (preview["orphaned_count"], preview["preserved_count"], listed) == (2, 1, ["lost"])


def test_the_action_is_registered_server_only_and_admin_only():
    from services.approval_execution import _ADMIN_ONLY, _REGISTRY, _SERVER_ONLY

    action.register_maintenance_delete_action()

    assert action.ACTION in _REGISTRY and action.ACTION in _SERVER_ONLY and action.ACTION in _ADMIN_ONLY
