# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Sync removals beyond a changed file's own chunks are proposed and applied only on approval (#20028)."""

import asyncio
import json
import re
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import knowledge_base
import knowledge_sync_incremental as sync_module
import knowledge_sync_removal_proposals as removals
from autobot_shared.principal import require_audit_actor_id
from knowledge.ingest_sanitize import merge_update_metadata
from knowledge.serving import STORE_CHROMA, clear_superseded, is_servable, mark_superseded
from knowledge_sync_incremental import FileMetadata, IncrementalKnowledgeSync, SyncMetrics
from knowledge_sync_replacement import SYNC_INGEST_ROUTE, is_replaceable
from models.approval import Approval
from services import approval_execution
from services.approval_gate_service import ApprovalGateService
from testkit.fake_approval_session import ApprovalClaimSession


def _meta(path, fact_ids, sync_time=None):
    return FileMetadata(
        path=str(path),
        relative_path=path.name,
        content_hash="h",
        size=1,
        modified_time=1.0,
        sync_time=sync_time,
        fact_ids=list(fact_ids),
        shared_fact_ids=[],
    )


def _is_pending_removal(o):
    return isinstance(o, Approval) and o.status == "pending" and o.context.get("action") == "kb_sync_removal"


def _is_other_pending_select(statement):
    """Only the other-pending-proposals SELECT: the bare ``context`` column, filtered through ``->>``.

    ``find_pending_proposal`` also filters on ``->>`` but selects whole rows, so it falls through.
    """
    if not getattr(statement, "is_select", False):
        return False
    if [c.key for c in statement.selected_columns] != ["context"]:
        return False
    sql = str(statement.compile())
    return "approvals.context" in sql and "->>" in sql


def _install_fakes(monkeypatch, session, kb, audited, events):
    async def _record(event):
        events.append(event)
        return True

    async def _audit(operation, **kwargs):
        audited.append((operation, kwargs))
        return True

    @asynccontextmanager
    async def _factory_session():
        yield session

    async def _get_kb():
        return kb

    async def _pending(service, action, key, value):
        return next((o for o in session.added if isinstance(o, Approval) and o.context.get(key) == value), None)

    monkeypatch.setattr(approval_execution, "_REGISTRY", {})
    monkeypatch.setattr(approval_execution, "_PROPOSERS", {})
    monkeypatch.setattr(approval_execution, "_DECLINED_HANDLERS", {})
    monkeypatch.setattr(ApprovalGateService, "_notify", AsyncMock())

    real_execute = session.execute

    async def _execute(statement, *args, **kwargs):
        """Answer the other-pending-proposals SELECT from the session's approvals, honouring its excluded id."""
        if not _is_other_pending_select(statement):
            return await real_execute(statement, *args, **kwargs)
        excluded = {v for v in statement.compile().params.values() if isinstance(v, uuid.UUID)}
        rows = [o.context for o in session.added if _is_pending_removal(o) and o.id not in excluded]
        return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: rows))

    monkeypatch.setattr(session, "execute", _execute)
    # Audit happens in these two modules (proposal rows, dispatcher failures); the removal rows go through
    # ``services.audit.audit.record`` below, so the removals module itself has no ``audit_log`` to patch.
    monkeypatch.setattr(approval_execution, "audit_log", _audit)
    monkeypatch.setattr("services.kb_cleanup_proposals.audit_log", _audit)
    monkeypatch.setattr("services.audit.audit.record", _record)
    monkeypatch.setattr("services.kb_cleanup_proposals.find_pending_proposal", _pending)
    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: _factory_session)
    monkeypatch.setattr(knowledge_base, "get_knowledge_base", _get_kb)


@pytest.fixture
def world(monkeypatch):
    """One approval session, one fake KB, an audit log, and the real registered executor."""
    session = ApprovalClaimSession()
    kb = MagicMock()
    kb.get_fact = MagicMock(return_value={"content": "x", "metadata": {}})
    kb.delete_fact = AsyncMock(return_value={"status": "success"})
    kb.update_fact = AsyncMock(return_value={"status": "success"})
    audited, events = [], []
    _install_fakes(monkeypatch, session, kb, audited, events)
    removals.register_sync_removal()
    return MagicMock(session=session, kb=kb, audited=audited, events=events)


DECIDER = uuid.uuid4()


def _approvals(world):
    return [o for o in world.session.added if isinstance(o, Approval)]


async def _approve(world, approval):
    """Approve as a verified human decider, as the route does."""
    await ApprovalGateService(world.session).approve(
        approval.id, decided_by="alice", author_type="human", comment=None, decider_id=DECIDER
    )


def _write_state(root, *metas):
    (root / "data").mkdir(exist_ok=True)
    state = {m.path: m.__dict__ for m in metas}
    (root / "data" / "file_metadata.json").write_text(json.dumps(state), encoding="utf-8")


def _sync(tmp_path, kb):
    sync = IncrementalKnowledgeSync.__new__(IncrementalKnowledgeSync)
    sync.project_root = tmp_path
    sync.file_metadata = {}
    sync.kb = kb
    sync.auto_invalidation_enabled = True
    sync.knowledge_ttl_hours = 1
    sync.max_concurrent_files = 2
    sync._scanned_paths = set()
    sync._vanished_paths = []
    sync._save_sync_state = AsyncMock()
    return sync


@pytest.mark.asyncio
async def test_a_partial_tree_removal_creates_a_proposal_and_deletes_nothing(tmp_path, world):
    sync = _sync(tmp_path, world.kb)
    gone = tmp_path / "gone.md"
    sync.file_metadata[str(gone)] = _meta(gone, ["f1", "f2"])
    await sync._remove_obsolete_knowledge([str(gone)])
    (approval,) = _approvals(world)
    assert approval.status == "pending" and approval.context["action"] == "kb_sync_removal"
    assert approval.context["kind"] == "partial_tree"
    assert approval.context["sources"] == {"gone.md": ["f1", "f2"]}
    assert approval.requested_by_agent == "service:kb-sync"
    world.kb.delete_fact.assert_not_awaited()
    ((operation, audit),) = world.audited
    assert operation == "knowledge.sync_removal_proposed"
    assert audit["resource"].startswith("kb-sync:") and audit["durable"] is True
    assert audit["details"] == {"approval_id": str(approval.id)}


@pytest.mark.asyncio
async def test_the_facts_of_a_deleted_directory_are_proposed(tmp_path, world):
    sync = _sync(tmp_path, world.kb)
    gone = tmp_path / "docs" / "doc.md"
    sync.file_metadata[str(gone)] = _meta(gone, ["d1"])
    await sync._remove_obsolete_knowledge([str(gone)], removals.DIRECTORY_MISSING)
    (approval,) = _approvals(world)
    assert approval.context["kind"] == "directory_missing" and approval.context["fact_ids"] == ["d1"]
    world.kb.delete_fact.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_rerun_does_not_stack_a_second_proposal(tmp_path, world):
    sync = _sync(tmp_path, world.kb)
    gone = tmp_path / "gone.md"
    sync.file_metadata[str(gone)] = _meta(gone, ["f1"])
    await sync._remove_obsolete_knowledge([str(gone)])
    await sync._remove_obsolete_knowledge([str(gone)])
    assert len(_approvals(world)) == 1


@pytest.mark.asyncio
async def test_approving_deletes_exactly_those_facts_with_an_audit_row_each(tmp_path, world):
    sync = _sync(tmp_path, world.kb)
    gone = tmp_path / "gone.md"
    sync.file_metadata[str(gone)] = _meta(gone, ["f1", "f2"])
    await sync._remove_obsolete_knowledge([str(gone)])
    (approval,) = _approvals(world)
    _write_state(tmp_path, _meta(tmp_path / "other.md", ["o1"]))
    await _approve(world, approval)
    assert [c.args[0] for c in world.kb.delete_fact.await_args_list] == ["f1", "f2"]
    assert [e.resource_id for e in world.events] == ["f1", "f2"]
    assert all(e.actor_id == str(DECIDER) for e in world.events)  # the verified decider, not the display name
    assert all(e.metadata["approval_id"] == str(approval.id) for e in world.events)


@pytest.mark.asyncio
async def test_rejecting_deletes_nothing(tmp_path, world):
    sync = _sync(tmp_path, world.kb)
    gone = tmp_path / "gone.md"
    sync.file_metadata[str(gone)] = _meta(gone, ["f1"])
    await sync._remove_obsolete_knowledge([str(gone)])
    (approval,) = _approvals(world)
    await ApprovalGateService(world.session).reject(approval.id, decided_by="alice", author_type="human", comment=None)
    world.kb.delete_fact.assert_not_awaited()


async def _run_sync_step(sync, tmp_path, monkeypatch, changed, new_ids):
    async def _process(_semaphore, _sync, file_path):
        return _meta(file_path, new_ids, sync_time=9e12)

    monkeypatch.setattr(sync_module, "_process_file_with_semaphore", _process)
    replaced_delete = AsyncMock(return_value=0)
    monkeypatch.setattr(sync_module, "delete_replaced_facts", replaced_delete)
    await sync._process_sync_changes(changed, [], SyncMetrics())
    return replaced_delete


@pytest.mark.asyncio
async def test_an_expired_fact_is_reindexed_and_its_old_copy_proposed_not_deleted(tmp_path, world, monkeypatch):
    sync = _sync(tmp_path, world.kb)
    doc = tmp_path / "doc.md"
    sync.file_metadata[str(doc)] = _meta(doc, ["old"], sync_time=1.0)
    sync._scanned_paths = {str(doc)}
    auto = await _run_sync_step(sync, tmp_path, monkeypatch, [], ["new"])
    assert sync.file_metadata[str(doc)].fact_ids == ["new"]  # refreshed by re-indexing
    (approval,) = _approvals(world)
    assert approval.context["kind"] == "expired" and approval.context["fact_ids"] == ["old"]
    auto.assert_awaited_once_with(world.kb, [])
    world.kb.delete_fact.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_changed_files_own_chunks_are_still_replaced_automatically(tmp_path, world, monkeypatch):
    sync = _sync(tmp_path, world.kb)
    doc = tmp_path / "doc.md"
    sync.file_metadata[str(doc)] = _meta(doc, ["old"])
    auto = await _run_sync_step(sync, tmp_path, monkeypatch, [Path(doc)], ["new"])
    auto.assert_awaited_once_with(world.kb, ["old"])
    assert _approvals(world) == []


@pytest.mark.asyncio
async def test_a_proposal_that_cannot_be_audit_logged_is_not_created_and_does_not_raise(tmp_path, world, monkeypatch):
    async def _refuse(operation, **kwargs):
        return False

    monkeypatch.setattr("services.kb_cleanup_proposals.audit_log", _refuse)
    sync = _sync(tmp_path, world.kb)
    gone = tmp_path / "gone.md"
    sync.file_metadata[str(gone)] = _meta(gone, ["f1"])
    await sync._remove_obsolete_knowledge([str(gone)])
    assert _approvals(world) == []
    world.kb.delete_fact.assert_not_awaited()


def test_the_executor_is_registered_with_this_module_as_its_proposer(world):
    assert approval_execution.registered_action_proposers()["kb_sync_removal"] == "knowledge_sync_removal_proposals"


def test_the_real_resolver_accepts_the_sync_service_actor():
    assert require_audit_actor_id(removals.SYNC_SERVICE_USER) == "service:kb-sync" == removals.SYNC_AUDIT_ACTOR


@pytest.mark.asyncio
async def test_a_path_that_reappeared_is_kept_and_a_still_missing_one_is_deleted(tmp_path, world):
    sync = _sync(tmp_path, world.kb)
    back, gone = tmp_path / "back.md", tmp_path / "gone.md"
    sync.file_metadata.update({str(back): _meta(back, ["b1"]), str(gone): _meta(gone, ["g1"])})
    await sync._remove_obsolete_knowledge([str(back), str(gone)])
    await asyncio.to_thread(back.write_text, "restored by a checkout", encoding="utf-8")
    (approval,) = _approvals(world)
    _write_state(tmp_path, *sync.file_metadata.values())
    await _approve(world, approval)
    assert [c.args[0] for c in world.kb.delete_fact.await_args_list] == ["g1"]
    bodies = [getattr(o, "body", "") for o in world.session.added]
    assert any("b1: source is back, kept" in body for body in bodies)


@pytest.mark.asyncio
async def test_a_fact_a_tracked_file_now_holds_is_kept(tmp_path, world):
    sync = _sync(tmp_path, world.kb)
    gone, other = tmp_path / "gone.md", tmp_path / "other.md"
    sync.file_metadata[str(gone)] = _meta(gone, ["g1"])
    await sync._remove_obsolete_knowledge([str(gone)])
    (approval,) = _approvals(world)
    _write_state(tmp_path, _meta(gone, ["g1"]), _meta(other, ["g1"]))
    await _approve(world, approval)
    world.kb.delete_fact.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_expired_fact_is_deleted_only_while_superseded(tmp_path, world, monkeypatch):
    sync = _sync(tmp_path, world.kb)
    doc = tmp_path / "doc.md"
    # an expired file exists: only supersession matters
    await asyncio.to_thread(doc.write_text, "still here", encoding="utf-8")
    sync.file_metadata[str(doc)] = _meta(doc, ["old", "again"], sync_time=1.0)
    sync._scanned_paths = {str(doc)}
    await _run_sync_step(sync, tmp_path, monkeypatch, [], ["new"])
    (approval,) = _approvals(world)
    _write_state(tmp_path, _meta(doc, ["new", "again"]))  # "again" is current again
    await _approve(world, approval)
    assert [c.args[0] for c in world.kb.delete_fact.await_args_list] == ["old"]


async def _approve_with_state(tmp_path, world, write):
    sync = _sync(tmp_path, world.kb)
    gone = tmp_path / "gone.md"
    sync.file_metadata[str(gone)] = _meta(gone, ["f1", "f2"])
    await sync._remove_obsolete_knowledge([str(gone)])
    (approval,) = _approvals(world)
    write(tmp_path / "data" / "file_metadata.json")
    await _approve(world, approval)
    world.kb.delete_fact.assert_not_awaited()
    assert not world.events


def _write_raw(text):
    def write(path):
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")

    return write


@pytest.mark.asyncio
async def test_a_missing_state_file_keeps_every_fact(tmp_path, world):
    await _approve_with_state(tmp_path, world, lambda path: None)
    assert any("tracked state unreadable, kept" in getattr(o, "body", "") for o in world.session.added)


@pytest.mark.asyncio
async def test_a_corrupt_state_file_keeps_every_fact(tmp_path, world):
    await _approve_with_state(tmp_path, world, _write_raw("{not json"))


@pytest.mark.asyncio
async def test_an_empty_state_map_keeps_every_fact(tmp_path, world):
    await _approve_with_state(tmp_path, world, _write_raw("{}"))


@pytest.mark.asyncio
async def test_a_new_batch_for_the_same_root_gets_its_own_proposal(tmp_path, world):
    sync = _sync(tmp_path, world.kb)
    one, two = tmp_path / "one.md", tmp_path / "two.md"
    sync.file_metadata.update({str(one): _meta(one, ["a"]), str(two): _meta(two, ["b"])})
    await sync._remove_obsolete_knowledge([str(one)])
    await sync._remove_obsolete_knowledge([str(two)])
    await sync._remove_obsolete_knowledge([str(two)])  # the exact batch again: still one proposal
    assert sorted(a.context["fact_ids"][0] for a in _approvals(world)) == ["a", "b"]


@pytest.mark.asyncio
async def test_an_approval_without_a_verified_decider_deletes_nothing(tmp_path, world):
    sync = _sync(tmp_path, world.kb)
    gone = tmp_path / "gone.md"
    sync.file_metadata[str(gone)] = _meta(gone, ["f1"])
    await sync._remove_obsolete_knowledge([str(gone)])
    (approval,) = _approvals(world)
    with pytest.raises(ValueError):
        await removals.execute_sync_removal(approval, world.session)
    world.kb.delete_fact.assert_not_awaited()


def test_the_model_declares_the_pending_unique_index():
    from models.approval import PENDING_KB_SYNC_REMOVAL_INDEX, PENDING_KB_SYNC_REMOVAL_WHERE

    assert PENDING_KB_SYNC_REMOVAL_INDEX == "uq_approvals_pending_kb_sync_removal"
    assert "kb_sync_removal" in PENDING_KB_SYNC_REMOVAL_WHERE


def _stored(world, **metadata_by_id):
    """Make ``get_fact`` return each id's metadata; ``update_fact`` records what it was asked to write."""
    world.kb.get_fact = MagicMock(
        side_effect=lambda fid: {"content": "x", "metadata": dict(metadata_by_id.get(fid, {}))}
    )
    world.kb.update_fact = AsyncMock(return_value={"status": "success"})


@pytest.mark.asyncio
async def test_proposing_withholds_each_fact_and_keeps_its_other_metadata(tmp_path, world):
    _stored(world, f1={"category": "docs"})
    gone = tmp_path / "gone.md"
    assert await removals.propose_removal(removals.PARTIAL_TREE, tmp_path, {gone.name: ["f1", "f2"]})
    written = {call.args[0]: call.kwargs["metadata"] for call in world.kb.update_fact.await_args_list}
    assert set(written) == {"f1", "f2"}
    assert written["f1"] == {"superseded_pending": True}  # a fragment: update_fact merges it into the metadata
    assert not is_servable({"category": "docs", **written["f1"]})


@pytest.mark.asyncio
async def test_a_failed_proposal_marks_nothing(tmp_path, world, monkeypatch):
    _stored(world)
    monkeypatch.setattr(removals, "_propose_in_session", AsyncMock(side_effect=RuntimeError("no row")))
    assert not await removals.propose_removal(removals.PARTIAL_TREE, tmp_path, {"a.md": ["f1"]})
    world.kb.update_fact.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_protected_fact_is_not_withheld(tmp_path, world):
    _stored(world, f1={"pinned": True})
    assert await removals.propose_removal(removals.PARTIAL_TREE, tmp_path, {"a.md": ["f1", "f2"]})
    assert [call.args[0] for call in world.kb.update_fact.await_args_list] == ["f2"]


@pytest.mark.asyncio
async def test_rejecting_the_proposal_serves_its_facts_again(tmp_path, world):
    _stored(world)
    gone = tmp_path / "gone.md"
    sync = _sync(tmp_path, world.kb)
    sync.file_metadata[str(gone)] = _meta(gone, ["f1"])
    await sync._remove_obsolete_knowledge([str(gone)])
    (approval,) = _approvals(world)
    _stored(world, f1={"superseded_pending": True})
    await ApprovalGateService(world.session).reject(approval.id, decided_by="alice", author_type="human", comment=None)
    world.kb.update_fact.assert_awaited_once_with("f1", metadata={"superseded_pending": False}, touch=False)


@pytest.mark.asyncio
async def test_rejecting_one_of_two_proposals_keeps_a_shared_fact_withheld(tmp_path, world):
    marked = {"superseded_pending": True}
    _stored(world, f1=marked, f2=marked, f3=marked)
    assert await removals.propose_removal(removals.PARTIAL_TREE, tmp_path, {"a.md": ["f1", "f2"]})
    assert await removals.propose_removal(removals.EXPIRED, tmp_path, {"b.md": ["f1", "f3"]})
    first, second = _approvals(world)
    await ApprovalGateService(world.session).reject(second.id, decided_by="a", author_type="human", comment=None)
    # the fake session applies a claim to the newest approval, which is the one rejected here
    assert [call.args[0] for call in world.kb.update_fact.await_args_list] == ["f3"]  # f1 is held by `first`
    assert first.status == "pending"


@pytest.mark.asyncio
async def test_a_fact_kept_after_approval_is_served_again(tmp_path, world):
    _stored(world, f1={"superseded_pending": True, "pinned": True})
    gone = tmp_path / "gone.md"
    sync = _sync(tmp_path, world.kb)
    sync.file_metadata[str(gone)] = _meta(gone, ["f1"])
    await sync._remove_obsolete_knowledge([str(gone)])
    (approval,) = _approvals(world)
    world.kb.update_fact.reset_mock()
    await _approve(world, approval)
    world.kb.delete_fact.assert_not_awaited()  # protected: kept
    world.kb.update_fact.assert_awaited_once_with("f1", metadata={"superseded_pending": False}, touch=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["expire", "withdraw"])
async def test_expiry_and_withdrawal_release_the_facts(tmp_path, world, how):
    _stored(world)
    gone = tmp_path / "gone.md"
    sync = _sync(tmp_path, world.kb)
    sync.file_metadata[str(gone)] = _meta(gone, ["f1"])
    await sync._remove_obsolete_knowledge([str(gone)])
    (approval,) = _approvals(world)
    _stored(world, f1={"superseded_pending": True})
    service = ApprovalGateService(world.session)
    if how == "expire":
        await service._expire_if_pending(approval.id)
    else:
        await service.withdraw(approval.id)
    world.kb.update_fact.assert_awaited_once_with("f1", metadata={"superseded_pending": False}, touch=False)


@pytest.mark.asyncio
async def test_re_proposing_an_open_batch_marks_again_without_a_second_proposal(tmp_path, world):
    _stored(world)
    entries = {"a.md": ["f1"]}
    assert await removals.propose_removal(removals.PARTIAL_TREE, tmp_path, entries)
    assert await removals.propose_removal(removals.PARTIAL_TREE, tmp_path, entries)
    assert len(_approvals(world)) == 1
    assert world.kb.update_fact.await_count == 2  # the mark is idempotent: it is written whenever it is absent


def test_a_mark_and_clear_round_trip_keeps_a_sync_fact_replaceable():
    sync_fact = {"ingest_route": SYNC_INGEST_ROUTE, "source": "a.md", "category": "docs"}
    assert is_replaceable(sync_fact)
    merge_update_metadata(sync_fact, mark_superseded(STORE_CHROMA), touch=False)
    assert is_replaceable(sync_fact)  # intended: still the sync's own unmodified chunk, only withheld
    merge_update_metadata(sync_fact, clear_superseded(STORE_CHROMA), touch=False)
    assert is_replaceable(sync_fact) and "updated_at" not in sync_fact
    merge_update_metadata(sync_fact, {})  # any ordinary update stamps updated_at ...
    assert not is_replaceable(sync_fact)  # ... and protects the fact


def test_the_other_pending_proposals_query_filters_on_status_type_action_and_the_excluded_id():
    excluded = uuid.uuid4()
    compiled = removals._other_pending_stmt(excluded).compile()
    sql, params = str(compiled), compiled.params

    def bound(pattern):
        """The values bound by the one clause matching *pattern*, in order."""
        match = re.search(pattern, sql)
        assert match, f"no clause {pattern!r} in: {sql}"
        return [params[name] for name in match.groups()]

    assert bound(r"approvals\.id != :(\w+)") == [excluded]
    assert bound(r"approvals\.status = :(\w+)") == ["pending"]
    assert bound(r"approvals\.approval_type = :(\w+)") == ["destructive_action"]
    assert bound(r"approvals\.context ->> :(\w+)\)? = :(\w+)") == ["action", "kb_sync_removal"]


@pytest.mark.asyncio
async def test_a_fact_the_sync_already_replaced_is_a_done_outcome_not_a_kept_one(tmp_path, world, monkeypatch):
    gone = tmp_path / "gone.md"
    sync = _sync(tmp_path, world.kb)
    sync.file_metadata[str(gone)] = _meta(gone, ["f1"])
    await sync._remove_obsolete_knowledge([str(gone)])
    (approval,) = _approvals(world)
    world.kb.get_fact = MagicMock(return_value=None)  # replaced by the sync while the proposal was pending
    outcome = AsyncMock()
    monkeypatch.setattr(removals, "record_cleanup_outcome", outcome)
    await _approve(world, approval)
    kwargs = outcome.await_args.kwargs
    assert kwargs["done"] is True and kwargs["reason"] is None


@pytest.mark.asyncio
async def test_a_superseded_fact_a_tracked_file_now_shares_is_kept_and_served_again(tmp_path, world, monkeypatch):
    """#22617: an exact duplicate lands the fact in another file's ``shared_fact_ids``; approval keeps and releases it."""
    _stored(world)
    assert await removals.propose_removal(removals.EXPIRED, tmp_path, {"doc.md": ["old"]})
    (approval,) = _approvals(world)
    _stored(world, old={"superseded_pending": True})
    holder = _meta(tmp_path / "other.md", [])
    holder.shared_fact_ids = ["old"]
    _write_state(tmp_path, _meta(tmp_path / "doc.md", ["new"]), holder)
    outcome = AsyncMock()
    monkeypatch.setattr(removals, "record_cleanup_outcome", outcome)
    await _approve(world, approval)
    world.kb.delete_fact.assert_not_awaited()
    assert outcome.await_args.kwargs["reason"] == "old: held by a tracked file, kept"
    world.kb.update_fact.assert_awaited_once_with("old", metadata={"superseded_pending": False}, touch=False)
