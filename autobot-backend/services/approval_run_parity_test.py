# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Each check and its handler, given the same facts, agree: both refuse, or both let it through (#24664)."""

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from services import approval_run_checks as checks

pytestmark = pytest.mark.asyncio


def _approval(**context):
    return SimpleNamespace(id=uuid.uuid4(), context=context)


@pytest.mark.parametrize(
    "name, count, shadowed, code",
    [
        ("kb_a", 0, set(), None),
        ("kb_a", None, set(), "collection_gone"),
        ("kb_a", 3, set(), "collection_not_empty"),
        ("kb_a", 0, {"kb_a"}, "collection_shadowed"),
        ("other", 0, set(), "not_kb_collection"),
    ],
)
async def test_empty_collection(monkeypatch, name, count, shadowed, code):
    from services import chroma_empty_collections as action

    found = None if count is None else SimpleNamespace(count=AsyncMock(return_value=count))
    client = SimpleNamespace(
        get_collection_or_none=AsyncMock(return_value=found), delete_collection_if_empty=AsyncMock(return_value=0)
    )
    monkeypatch.setattr(action, "get_async_chromadb_client", AsyncMock(return_value=client))
    monkeypatch.setattr(action, "names_shadowed_in_default", AsyncMock(return_value=shadowed))
    monkeypatch.setattr(action, "own_store_path", lambda: "own")
    monkeypatch.setattr(action, "is_kb_collection", lambda n: n.startswith("kb_"))
    assert await checks.empty_collection(_approval(collection=name), None) == code
    done, _reason = await action.delete_empty_collection(name)
    assert done is (code is None)


@pytest.mark.parametrize("found, refused", [(2, False), (3, False), (4, True)])
async def test_a_count_partly_gone_passes_and_more_is_refused(found, refused):
    from services.approval_execution import ActionRefused
    from services.kb_approved_delete import more_than_approved, refuse_more_than_approved

    approval = _approval(plan={"chunks": 3})
    assert more_than_approved(approval, found, "chunks") is refused
    call = refuse_more_than_approved(
        AsyncMock(), approval, found, count_key="chunks", unit="chunks", refused_details=lambda *_: {}
    )
    if refused:
        with pytest.raises(ActionRefused):
            await call
    else:
        await call


@pytest.mark.parametrize("stored, code", [(None, "record_gone"), ({"connector_type": "nobody"}, "record_gone")])
async def test_credential_strip(monkeypatch, stored, code):
    import json

    from services import connector_credential_scan as scan

    monkeypatch.setattr(scan, "_read_raw", lambda _cid: None if stored is None else json.dumps(stored))
    assert await checks.credential_strip(_approval(connector_id="c1"), None) == code
    done, _reason = await scan.strip_sensitive_fields("c1")
    assert done is False


async def test_credential_strip_lets_a_record_that_still_holds_the_value_through(monkeypatch):
    import json

    from services import connector_credential_scan as scan

    stored = {"connector_type": "synthetic", "secret_id": "s1", "config": {"api_key": "v"}}
    monkeypatch.setattr(scan, "_read_raw", lambda _cid: json.dumps(stored))
    monkeypatch.setattr(scan, "sensitive_fields_for", lambda _type: frozenset({"api_key"}))
    monkeypatch.setattr(scan, "_secret_holds", AsyncMock(return_value=None))
    monkeypatch.setattr(scan, "_rewrite", lambda *_args: None)
    assert await checks.credential_strip(_approval(connector_id="c1"), None) is None
    done, _reason = await scan.strip_sensitive_fields("c1")
    assert done is True


@pytest.mark.parametrize(
    "record, acceptable",
    [
        ({}, False),
        ({"status": "completed", "service_type": "secrets", "completed_at": "not a date", "integrity_ok": True}, False),
        (
            {
                "status": "completed",
                "service_type": "secrets",
                "completed_at": datetime.now(timezone.utc).isoformat(),
                "integrity_ok": True,
            },
            True,
        ),
    ],
)
async def test_oauth_backup(monkeypatch, record, acceptable):
    from services import secrets_backup_verifier as verifier

    monkeypatch.setattr(verifier, "internal_api_key", lambda: "k")
    monkeypatch.setattr(verifier, "_fetch", AsyncMock(return_value=record))
    code = await checks.oauth_backup(_approval(backup_reference="snap"), None)
    assert code == (None if acceptable else "backup_unverifiable")
    assert await verifier.verify_backup("snap") is acceptable


async def test_a_backup_that_cannot_be_read_is_claimed_neither_way_and_the_run_refuses(monkeypatch):
    from services import secrets_backup_verifier as verifier

    monkeypatch.setattr(verifier, "internal_api_key", lambda: "k")
    monkeypatch.setattr(verifier, "_fetch", AsyncMock(side_effect=OSError("down")))
    assert await checks.oauth_backup(_approval(backup_reference="snap"), None) is None
    assert await verifier.verify_backup("snap") is False


@pytest.mark.parametrize(
    "known, present, code",
    [(set(), True, None), ({"abc"}, True, "no_longer_orphaned"), (set(), False, "no_longer_orphaned")],
)
async def test_orphan_storage(monkeypatch, tmp_path, known, present, code):
    from api.codebase_analytics import orphan_clone_detector as detector
    from services import orphan_storage

    if present:
        (tmp_path / "abc").mkdir()
    monkeypatch.setattr(detector, "CODE_SOURCES_BASE", tmp_path)
    monkeypatch.setattr(detector, "registered_source_ids", AsyncMock(return_value=known))
    monkeypatch.setattr(orphan_storage, "orphan_grace_period_hours", lambda: 0)
    monkeypatch.setattr(orphan_storage, "_REGISTRY", {})
    detector.register_clone_detector()
    request = _approval(provider=detector.PROVIDER, candidate_id="abc")
    assert await checks.orphan_storage(request, None) == code
    assert (await orphan_storage.delete_candidate(detector.PROVIDER, "abc")).deleted is (code is None)


async def test_source_code_graph(monkeypatch):
    from services import source_code_graph_cleanup_action as action

    monkeypatch.setattr(action, "_source_exists", AsyncMock(return_value=True))
    monkeypatch.setattr(action, "record_cleanup_outcome", AsyncMock())
    delete = AsyncMock()
    monkeypatch.setattr(action, "_delete_graph", delete)
    request = _approval(source_id="s1")
    assert await checks.source_code_graph(request, None) == "source_registered"
    with pytest.raises(RuntimeError):
        await action.execute_source_code_graph_cleanup(request, None)
    delete.assert_not_awaited()


@pytest.mark.parametrize(
    "listed, dim, code", [(True, 3, None), (False, 3, "collection_gone"), (True, 5, "space_changed")]
)
async def test_embedding_space(monkeypatch, listed, dim, code):
    from knowledge import backends
    from services.knowledge import collection_space_stamp_action as action

    stored: dict = {}
    collection = SimpleNamespace(metadata=stored, peek=lambda limit: {"embeddings": [[0.0] * dim]})
    collection.modify_metadata = stored.update
    client = MagicMock()
    client.list_collections.return_value = [SimpleNamespace(name="kb_a")] if listed else []
    client.get_collection.return_value = collection
    monkeypatch.setattr(backends, "get_default_client", lambda **_kw: client)
    request = _approval(collection="kb_a", model="m", dim=3)
    assert await checks.embedding_space(request, None) == code
    assert (action._stamp("kb_a", action.EmbeddingProvenance("m", 3)) is None) is (code is None)


@pytest.mark.parametrize("staged, unused, code", [(False, True, None), (True, True, "copy_already_staged")])
async def test_transcriber_store(monkeypatch, tmp_path, staged, unused, code):
    from services import transcriber_store_relocation_action as action

    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    (old / action.TRANSCRIBER_DB_NAME).touch()
    monkeypatch.setattr(action, "store_location_overridden", lambda: False)
    monkeypatch.setattr(action, "transcriber_data_dir", lambda: new)
    config = SimpleNamespace(path=SimpleNamespace(resolve=lambda _sub: old))
    monkeypatch.setattr(action, "config", config)  # the settings model takes no attribute
    monkeypatch.setattr(action, "is_staged", lambda _new: staged)
    monkeypatch.setattr(action, "destination_is_unused", lambda _new: unused)
    request = _approval(old=str(old.resolve()), new=str(new))
    assert await checks.transcriber_store(request, None) == code
    if code is None:
        assert action._plan_for(request) == (old.resolve(), new)
    else:
        with pytest.raises(action.StoreRelocationRefused):
            action._plan_for(request)


_ROWS = {"fact_rows": 2, "fact_rows_through": "2027-01-01T00:00:00+00:00"}


@pytest.mark.parametrize(
    "plan, code",
    [
        ({**_ROWS, "databases": [], "chroma_collections": [{"name": "kb_a"}]}, None),
        ({**_ROWS, "databases": [], "chroma_collections": [{"name": "gone"}]}, "plan_invalid"),
        ({"databases": [], "chroma_collections": [{"name": "kb_a"}]}, "plan_invalid"),
        ({**_ROWS, "fact_rows_through": "x", "databases": [], "chroma_collections": []}, "plan_invalid"),
        (None, "plan_invalid"),
    ],
)
async def test_kb_wipe(monkeypatch, plan, code):
    from services import kb_wipe_action as action

    monkeypatch.setattr(action, "kb_collection_names", lambda: ["kb_a"])
    monkeypatch.setattr(action, "refuse_where_the_kb_would_not_start", AsyncMock())
    monkeypatch.setattr(action, "_refuse_during_a_model_switch", AsyncMock())
    request = _approval(plan=plan)
    assert await checks.kb_wipe(request, None) == code
    if code is None:
        assert (await action._frozen_scope(request))["collections"] == ["kb_a"]
    else:
        with pytest.raises(ValueError):
            await action._frozen_scope(request)


@pytest.mark.parametrize("version, code", [(1, None), (2, "copies_changed")])
async def test_secret_duplicates(monkeypatch, version, code):
    from services import secret_duplicate_cleanup_action as action

    keep, drop = uuid.uuid4(), uuid.uuid4()
    rows = [SimpleNamespace(id=i, owner_vault="v", name="n", version=version) for i in (keep, drop)]
    monkeypatch.setattr(action, "_group_rows", AsyncMock(return_value=rows))
    monkeypatch.setattr(action, "_actor_of", lambda _a: None)
    monkeypatch.setattr(action, "_survivor_still_works", AsyncMock(return_value=True))
    request = _approval(survivor_id=str(keep), removal_ids=[str(drop)], versions={str(keep): 1, str(drop): 1})
    request.decided_by_user = "alice"
    assert await checks.secret_duplicates(request, None) == code
    if code is None:
        await action._review_of(request, None)
    else:
        with pytest.raises(ValueError):
            await action._review_of(request, None)


@pytest.mark.parametrize("exists, code", [(True, None), (False, "chat_gone")])
async def test_chat_owner(monkeypatch, exists, code):
    import chat_history
    from services import chat_session_owner_action_20030_test as owner

    manager = owner._Manager({"s1": None} if exists else {})
    monkeypatch.setattr(chat_history, "ChatHistoryManager", lambda: manager)
    request = owner._approval()
    assert await checks.chat_owner(request, owner._session()) == code
    if code is None:
        await owner._run(manager, request, owner._session())
    else:
        with pytest.raises(ValueError):
            await owner._run(manager, request, owner._session())
    assert bool(manager.written) is (code is None)


@pytest.mark.parametrize(
    "state, code",
    [
        (({"created_at": "t1"}, 2), None),  # partly gone: still deletable
        (({"created_at": "t1"}, 4), "more_than_approved"),
        (({"created_at": "t2"}, 3), "collection_replaced"),
        (None, "collection_gone"),
    ],
)
@pytest.mark.parametrize("op, check", [("DELETE", "collection_delete"), ("BULK_DELETE", "collection_bulk_delete")])
async def test_collection_delete(monkeypatch, op, check, state, code):
    from services import kb_collection_delete_action as action
    from services.approval_execution import ActionRefused

    selector = {"collection_id": "c1", "delete_facts": True}
    monkeypatch.setattr(action, "_kb", AsyncMock(return_value=None))
    monkeypatch.setattr(action, "_check_scope", lambda _op, _a: selector)
    monkeypatch.setattr(action, "collection_state", AsyncMock(return_value=state))
    request = _approval(plan={"created_at": "t1", "facts": 3})
    assert await getattr(checks, check)(request, None) == code
    run = action._guarded_state(getattr(action, op), request, None, selector, AsyncMock())
    if code is None:
        await run
    else:
        with pytest.raises(ActionRefused):
            await run


@pytest.mark.parametrize(
    "status, same_pause, code",
    [("paused", True, None), ("paused", False, "pause_ended"), ("idle", True, "pause_ended")],
)
async def test_agent_pause(monkeypatch, status, same_pause, code):
    from api import heartbeat_resume_request as action
    from services import heartbeat_scheduler
    from services.approval_execution import ActionRefused, set_verified_decider

    named = uuid.uuid4()
    state = SimpleNamespace(status=status, control_id=named if same_pause else uuid.uuid4(), agent_id="a1")
    find = AsyncMock(return_value=state)
    monkeypatch.setattr(heartbeat_scheduler, "_find_state", find)
    monkeypatch.setattr(action, "_find_state", find)
    monkeypatch.setattr(action, "add_system_comment", AsyncMock())
    resume = AsyncMock()
    monkeypatch.setattr(action, "apply_resume", resume)
    request = _approval(agent_id="a1", control_id=str(named))
    request.status, request.requested_by_agent = "approved", "someone"
    assert await checks.agent_pause(request, MagicMock()) == code
    set_verified_decider(request, uuid.uuid4())
    if code:
        with pytest.raises(ActionRefused):
            await action.resume_approved_agent(request, MagicMock(), MagicMock())
    else:
        await action.resume_approved_agent(request, MagicMock(), MagicMock())
    assert resume.await_count == (0 if code else 1)


@pytest.mark.parametrize("found, code", [(3, None), (2, None), (4, "more_than_approved"), (0, "facts_gone")])
async def test_documents_delete(monkeypatch, found, code):
    from services import kb_collection_delete_action as action
    from services.approval_execution import ActionRefused

    selector = action.documents_selector([str(uuid.UUID(int=1))])
    monkeypatch.setattr(action, "_kb", AsyncMock(return_value=None))
    monkeypatch.setattr(action, "selected_facts_count", AsyncMock(return_value=found))
    request = _approval(plan={"selector": selector, "facts": 3})
    assert await checks.documents_delete(request, None) == code
    run = action._guarded_state(action.DOCUMENTS_DELETE, request, None, selector, AsyncMock())
    if code is None:
        assert await run == found
    else:
        with pytest.raises(ActionRefused):
            await run


@pytest.mark.parametrize(
    "found, own_selector, code",
    [(2, True, None), (3, True, "more_than_approved"), (2, False, "selector_changed")],
)
async def test_claude_md(monkeypatch, found, own_selector, code):
    from services import claude_md_reindex_action as action
    from services.approval_execution import ActionRefused

    selector = action._selector() if own_selector else {}
    keys = [f"doc:{n}" for n in range(found)]
    monkeypatch.setattr(action, "default_client", lambda _database: None)
    monkeypatch.setattr(action, "matching_chunk_keys", lambda _client: keys)
    monkeypatch.setattr(action, "_audit", AsyncMock(return_value=True))
    monkeypatch.setattr(action, "run_audited_delete", AsyncMock(return_value=found))
    request = _approval(plan={"selector": selector, "indexes": [], "chunks": 2})
    assert await checks.claude_md(request, None) == code

    async def run():  # the handler's two guards, in its order
        action._check_scope(request)
        await action._refuse_then_delete(request, False, keys)

    if code is None:
        await run()
    else:
        with pytest.raises(ActionRefused):
            await run()
    assert action.run_audited_delete.await_count == (1 if code is None else 0)


@pytest.mark.parametrize("named, code", [("graph", None), ("other", "wrong_collection")])
async def test_code_graph(monkeypatch, named, code):
    from services import code_graph_unscoped_cleanup as action
    from services.approval_execution import ActionRefused

    delete = AsyncMock(return_value=(1, None))
    monkeypatch.setattr(action, "collection_name", lambda: "graph")
    monkeypatch.setattr(action, "delete_unscoped_records", delete)
    monkeypatch.setattr(action, "record_cleanup_outcome", AsyncMock())
    request = _approval(collection=named)
    assert await checks.code_graph(request, None) == code
    if code is None:
        await action.execute_unscoped_delete(request, None)
    else:
        with pytest.raises(ActionRefused):
            await action.execute_unscoped_delete(request, None)
    assert delete.await_count == (1 if code is None else 0)


@pytest.mark.parametrize("node, code", [("here", None), ("elsewhere", "other_installation")])
async def test_env_backup_copies(monkeypatch, node, code):
    from services import install_cleanup_actions as action

    plan = MagicMock(return_value=SimpleNamespace(refused=None, targets=[]))
    monkeypatch.setattr(action, "node_identity", lambda: "here")
    monkeypatch.setattr(action, "is_self_approval", AsyncMock(return_value=False))
    monkeypatch.setattr(action, "install_root", lambda: None)
    monkeypatch.setattr(action, "plan_env_copies", plan)
    monkeypatch.setattr(action, "_audit", AsyncMock())
    monkeypatch.setattr(action, "add_system_comment", AsyncMock())
    request = _approval(node=node)
    assert await checks.env_backup_copies(request, None) == code
    if code is None:
        await action.execute_env_copies_cleanup(request, None)
    else:
        with pytest.raises(ValueError):
            await action.execute_env_copies_cleanup(request, None)
    assert plan.call_count == (1 if code is None else 0)
