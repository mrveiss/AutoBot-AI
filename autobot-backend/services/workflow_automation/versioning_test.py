# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Workflow versions can be listed, diffed and restored, and every edit saves one (#20711).

The store is an in-memory subclass of the real ``WorkflowVersionStore`` (only its three Redis
touching methods are replaced), so list order, the diff and the version numbering run for real.
The routes are driven through ``TestClient`` with only ``get_current_user`` and the manager
stood in for, as ``workflow_ownership_test`` does.
"""

import asyncio
import logging
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from auth_middleware import get_current_user
from services.workflow_versioning import VersionStoreUnavailable, WorkflowVersion, WorkflowVersionStore

from . import routes, version_routes, versioning
from .models import ActiveWorkflow, AutomationMode, WorkflowStep
from .versioning import definition_snapshot, record_version

OWNER = {"user_id": "u-alice", "role": "admin"}  # a command workflow is created by an admin (#19807)
OTHER_ADMIN = {"user_id": "u-root", "role": "admin"}
OTHER_USER = {"user_id": "u-bob", "role": "user"}
OWNER_NOT_ADMIN = {"user_id": "u-alice", "role": "user"}


class _MemoryStore(WorkflowVersionStore):
    """The real store with its Redis reads and writes held in a dict shared by all instances."""

    records: dict = {}

    async def save_version(self, workflow_id, data, notes="", *, pending=False):
        mine = self.records.setdefault(workflow_id, {})
        number = max(mine, default=0) + 1
        mine[number] = WorkflowVersion(
            workflow_id, number, data, datetime.now(timezone.utc).isoformat(), notes, pending=pending
        )
        return number

    async def publish_version(self, workflow_id, version):
        self.records[workflow_id][version].pending = False

    async def get_version(self, workflow_id, version, *, strict=False):
        found = self.records.get(workflow_id, {}).get(version)
        return None if found is not None and found.pending else found

    async def delete_version(self, workflow_id, version):
        return self.records.get(workflow_id, {}).pop(version, None) is not None

    async def list_versions(self, workflow_id, *, strict=False):
        found = self.records.get(workflow_id, {})
        return [
            {"workflow_id": workflow_id, "version": n, "created_at": v.created_at, "notes": v.notes}
            for n, v in sorted(found.items(), reverse=True)
            if not v.pending
        ]


def _step(step_id: str, command: str = "echo hi") -> WorkflowStep:
    return WorkflowStep(step_id=step_id, command=command, description=f"run {step_id}")


def _workflow(**changes) -> ActiveWorkflow:
    base = dict(
        workflow_id="wf-1",
        name="deploy",
        description="d",
        session_id="s-1",
        steps=[_step("step_1"), _step("step_2", "echo two")],
        automation_mode=AutomationMode.SEMI_AUTOMATIC,
        owner_id="u-alice",
    )
    return ActiveWorkflow(**{**base, **changes})


class _Manager:
    def __init__(self, workflow):
        self.active_workflows = {workflow.workflow_id: workflow}
        self.completed_workflows = {}


@pytest.fixture(autouse=True)
def memory_store(monkeypatch):
    _MemoryStore.records = {}
    versioning._ROUTING_REPAIR.clear()
    monkeypatch.setattr(versioning, "ROLLBACK_RETRY_DELAY_SECONDS", 0)
    for module in (versioning, version_routes):
        monkeypatch.setattr(module, "WorkflowVersionStore", _MemoryStore)
    monkeypatch.setattr(versioning, "save_notification_config", AsyncMock())
    return _MemoryStore


def _client(monkeypatch, caller, workflow=None):
    workflow = workflow or _workflow()
    manager = _Manager(workflow)
    monkeypatch.setattr(routes, "get_workflow_manager", lambda: manager)
    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[get_current_user] = lambda: caller
    return TestClient(app, raise_server_exceptions=False), workflow


async def _two_versions(workflow):
    await record_version(workflow, "initial version")
    workflow.steps = [_step("step_1", "echo changed"), _step("step_3")]
    workflow.name = "deploy v2"
    await record_version(workflow, "edited")


# ---- AC1: list, diff, restore with owner checks ----------------------------------------------


@pytest.mark.asyncio
async def test_list_returns_versions_newest_first_and_paginates(monkeypatch):
    client, workflow = _client(monkeypatch, OWNER)
    await _two_versions(workflow)
    await record_version(workflow, "third")
    body = client.get("/workflow_versions/wf-1").json()
    assert [v["version"] for v in body["versions"]] == [3, 2, 1]
    assert body["total"] == 3
    page = client.get("/workflow_versions/wf-1", params={"limit": 1, "offset": 1}).json()
    assert [v["version"] for v in page["versions"]] == [2]
    assert page["total"] == 3


@pytest.mark.asyncio
async def test_diff_reports_step_and_field_changes(monkeypatch):
    client, workflow = _client(monkeypatch, OWNER)
    await _two_versions(workflow)
    body = client.get("/workflow_versions/wf-1/diff", params={"from_version": 1, "to_version": 2}).json()
    assert [s["step_id"] for s in body["added"]] == ["step_3"]
    assert [s["step_id"] for s in body["removed"]] == ["step_2"]
    assert body["modified"][0]["changed_fields"]["command"] == {"from": "echo hi", "to": "echo changed"}
    assert body["changed_fields"]["name"] == {"from": "deploy", "to": "deploy v2"}


@pytest.mark.asyncio
async def test_diff_of_an_unknown_version_is_404(monkeypatch):
    client, workflow = _client(monkeypatch, OWNER)
    await _two_versions(workflow)
    response = client.get("/workflow_versions/wf-1/diff", params={"from_version": 1, "to_version": 9})
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_restore_appends_a_new_version_equal_to_the_restored_one(monkeypatch):
    client, workflow = _client(monkeypatch, OWNER)
    await _two_versions(workflow)
    original = _MemoryStore.records["wf-1"][1].data
    response = client.post("/workflow_versions/wf-1/restore/1")
    assert response.status_code == 200
    assert response.json()["new_version"] == 3
    assert response.json()["restored_from"] == 1
    assert _MemoryStore.records["wf-1"][3].data == original  # new version equals the restored one
    assert sorted(_MemoryStore.records["wf-1"]) == [1, 2, 3]  # nothing rewritten or removed
    assert _MemoryStore.records["wf-1"][3].notes == "restored from version 1"
    assert workflow.name == "deploy"
    assert [s.command for s in workflow.steps] == ["echo hi", "echo two"]


@pytest.mark.asyncio
async def test_restore_keeps_step_type_and_config_that_the_status_dict_drops(monkeypatch):
    client, workflow = _client(monkeypatch, OWNER, _workflow(steps=[]))
    workflow.steps = [
        WorkflowStep(step_id="v", command="", description="d", step_type="vision-capture", step_config={"a": 1})
    ]
    await record_version(workflow, "initial version")
    workflow.steps = []
    assert client.post("/workflow_versions/wf-1/restore/1").status_code == 200
    assert (workflow.steps[0].step_type, workflow.steps[0].step_config) == ("vision-capture", {"a": 1})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,path", [("get", "/workflow_versions/wf-1"), ("post", "/workflow_versions/wf-1/restore/1")]
)
async def test_a_user_who_does_not_own_the_workflow_is_refused(monkeypatch, method, path):
    client, workflow = _client(monkeypatch, OTHER_USER)
    await _two_versions(workflow)
    assert getattr(client, method)(path).status_code == 403


@pytest.mark.asyncio
async def test_diff_is_refused_to_a_non_owner(monkeypatch):
    client, workflow = _client(monkeypatch, OTHER_USER)
    await _two_versions(workflow)
    assert client.get("/workflow_versions/wf-1/diff", params={"from_version": 1, "to_version": 2}).status_code == 403


@pytest.mark.asyncio
async def test_restore_needs_command_permission_even_for_the_owner(monkeypatch):
    client, workflow = _client(monkeypatch, OWNER_NOT_ADMIN)
    await _two_versions(workflow)
    assert client.post("/workflow_versions/wf-1/restore/1").status_code == 403
    assert workflow.name == "deploy v2"


@pytest.mark.asyncio
async def test_an_admin_who_is_not_the_owner_may_list(monkeypatch):
    client, workflow = _client(monkeypatch, OTHER_ADMIN)
    await _two_versions(workflow)
    assert client.get("/workflow_versions/wf-1").status_code == 200


def test_an_unknown_workflow_is_404(monkeypatch):
    client, _ = _client(monkeypatch, OWNER)
    assert client.get("/workflow_versions/nope").status_code == 404


# ---- AC2: every edit saves a version ---------------------------------------------------------


@pytest.mark.asyncio
async def test_a_notification_config_edit_saves_a_version(monkeypatch):
    monkeypatch.setattr(routes, "save_notification_config", AsyncMock())
    client, workflow = _client(monkeypatch, OWNER)
    await record_version(workflow, "initial version")
    response = client.put("/notification_config/wf-1", json={"enabled": True, "email_recipients": ["a@example.com"]})
    assert response.status_code == 200
    versions = _MemoryStore.records["wf-1"]
    assert sorted(versions) == [1, 2]
    assert versions[2].notes == "notification config updated"
    assert versions[2].data["notification_config"]["email_recipients"] == ["a@example.com"]


@pytest.mark.asyncio
async def test_creation_saves_the_definition_through_the_same_hook(monkeypatch):
    from .manager import WorkflowAutomationManager

    monkeypatch.setattr(WorkflowAutomationManager, "__init__", lambda self: setattr(self, "active_workflows", {}))
    manager = WorkflowAutomationManager()
    manager.messenger = manager._owner_records = MagicMock()  # the links to the other processes
    workflow_id = await manager.create_automated_workflow("n", "d", [_step("step_1")], "s-1", owner_id="u-alice")
    version = _MemoryStore.records[workflow_id][1]
    assert version.notes == "initial version"
    assert version.data == definition_snapshot(manager.active_workflows[workflow_id])


# ---- AC3: restore while a run is in progress -------------------------------------------------


@pytest.mark.asyncio
async def test_restore_during_a_run_is_refused_with_409_and_changes_nothing(monkeypatch):
    client, workflow = _client(monkeypatch, OWNER)
    await _two_versions(workflow)
    workflow.started_at = datetime.now(timezone.utc)  # running: started, not completed
    response = client.post("/workflow_versions/wf-1/restore/1")
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "WORKFLOW_RESTORE_RUNNING"
    assert "running" in response.json()["detail"]["message"]
    assert workflow.name == "deploy v2"
    assert sorted(_MemoryStore.records["wf-1"]) == [1, 2]  # no version written


@pytest.mark.asyncio
async def test_a_paused_run_is_still_in_progress(monkeypatch):
    client, workflow = _client(monkeypatch, OWNER)
    await _two_versions(workflow)
    workflow.started_at = datetime.now(timezone.utc)
    workflow.is_paused = True
    assert client.post("/workflow_versions/wf-1/restore/1").status_code == 409


@pytest.mark.asyncio
async def test_restore_after_the_run_finished_is_refused_too(monkeypatch):
    client, workflow = _client(monkeypatch, OWNER)
    await _two_versions(workflow)
    workflow.started_at = workflow.completed_at = datetime.now(timezone.utc)
    response = client.post("/workflow_versions/wf-1/restore/1")
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "WORKFLOW_RESTORE_FINISHED"
    assert "finished" in response.json()["detail"]["message"]


@pytest.mark.asyncio
async def test_an_unavailable_history_leaves_the_workflow_unchanged(monkeypatch):
    client, workflow = _client(monkeypatch, OWNER)
    await _two_versions(workflow)
    monkeypatch.setattr(_MemoryStore, "save_version", AsyncMock(return_value=None))
    assert client.post("/workflow_versions/wf-1/restore/1").status_code == 503
    assert workflow.name == "deploy v2"


@pytest.mark.asyncio
async def test_a_malformed_snapshot_is_422_and_changes_nothing(monkeypatch):
    client, workflow = _client(monkeypatch, OWNER)
    await _two_versions(workflow)
    _MemoryStore.records["wf-1"][1].data = {"name": "x", "steps": [{"description": "no id"}]}
    refused = client.post("/workflow_versions/wf-1/restore/1")
    assert refused.status_code == 422
    assert refused.json()["detail"] == version_routes._ERR_SNAPSHOT_INVALID  # fixed text, never the validation error
    assert workflow.name == "deploy v2"


@pytest.mark.asyncio
async def test_a_paused_run_is_refused_with_the_running_code(monkeypatch):
    client, workflow = _client(monkeypatch, OWNER)
    await _two_versions(workflow)
    workflow.started_at = datetime.now(timezone.utc)
    workflow.is_paused = True
    assert client.post("/workflow_versions/wf-1/restore/1").json()["detail"]["code"] == "WORKFLOW_RESTORE_RUNNING"


@pytest.mark.asyncio
async def test_the_list_says_whether_a_restore_is_possible(monkeypatch):
    client, workflow = _client(monkeypatch, OWNER)
    await _two_versions(workflow)
    assert client.get("/workflow_versions/wf-1").json()["restorable"] is True
    workflow.started_at = datetime.now(timezone.utc)
    assert client.get("/workflow_versions/wf-1").json()["restorable"] is False


def _old_creation_snapshot(workflow, **changes) -> dict:
    """What creation saved before #20711: the full ``to_status_dict`` (run progress, no step_type/config)."""
    return {**workflow.to_status_dict(), **changes}


@pytest.mark.asyncio
async def test_an_old_format_snapshot_restores_with_defaults_and_diffs_without_run_noise(monkeypatch):
    client, workflow = _client(monkeypatch, OWNER)
    old = _old_creation_snapshot(workflow)
    _MemoryStore.records["wf-1"] = {1: WorkflowVersion("wf-1", 1, old, "2026-01-01T00:00:00+00:00", "")}
    workflow.name = "renamed"
    await record_version(workflow, "edited")  # version 2, new format
    diff = client.get("/workflow_versions/wf-1/diff", params={"from_version": 1, "to_version": 2}).json()
    assert set(diff["changed_fields"]) <= {"name", "automation_mode", "notification_config"}
    assert diff["changed_fields"]["name"] == {"from": "deploy", "to": "renamed"}
    assert not {"workflow_id", "session_id", "is_paused", "started_at", "created_at"} & set(diff["changed_fields"])
    assert client.post("/workflow_versions/wf-1/restore/1").status_code == 200
    assert workflow.name == "deploy"
    assert [s.command for s in workflow.steps] == ["echo hi", "echo two"]
    assert all(s.step_type == "command_execution" and s.step_config is None for s in workflow.steps)
    noise = {"status", "started_at", "completed_at", "risk_tier"}
    assert not any(noise & set(m["changed_fields"]) for m in diff["modified"])
    assert diff["modified"] == []  # legacy-absent estimated_duration/step_type are defaults, not edits


@pytest.mark.asyncio
async def test_a_workflow_cancelled_before_it_started_is_finished_not_restorable(monkeypatch):
    client, workflow = _client(monkeypatch, OWNER)
    await _two_versions(workflow)
    workflow.completed_at = datetime.now(timezone.utc)  # plan rejected: completed, never started
    assert client.get("/workflow_versions/wf-1").json()["restorable"] is False
    response = client.post("/workflow_versions/wf-1/restore/1")
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "WORKFLOW_RESTORE_FINISHED"


@pytest.mark.asyncio
async def test_a_failed_routing_write_is_503_and_leaves_the_workflow_unchanged(monkeypatch):
    client, workflow = _client(monkeypatch, OWNER)
    await _two_versions(workflow)
    monkeypatch.setattr(versioning, "save_notification_config", AsyncMock(side_effect=ConnectionError("down")))
    workflow.name = "edited"
    assert client.post("/workflow_versions/wf-1/restore/1").status_code == 503
    assert workflow.name == "edited"


@pytest.mark.asyncio
async def test_a_notification_edit_records_the_definition_captured_before_its_await(monkeypatch):
    workflow = _workflow()
    captured = definition_snapshot(workflow)
    workflow.name = "a later edit"
    await record_version(workflow, "edit", captured)
    assert _MemoryStore.records["wf-1"][1].data["name"] == "deploy"


@pytest.mark.asyncio
async def test_an_unreachable_history_is_503_on_the_reads_not_an_empty_list(monkeypatch):
    client, _ = _client(monkeypatch, OWNER)

    async def down(self, *args, **kwargs):
        raise VersionStoreUnavailable("version history is unavailable")

    monkeypatch.setattr(_MemoryStore, "list_versions", down)
    monkeypatch.setattr(_MemoryStore, "get_version", down)
    assert client.get("/workflow_versions/wf-1").status_code == 503
    assert client.get("/workflow_versions/wf-1/diff", params={"from_version": 1, "to_version": 2}).status_code == 503
    assert client.post("/workflow_versions/wf-1/restore/1").status_code == 503


# ---- restore compensation, rollback failure and rollback clobber (#20711) --------------------


def _start_during_routing_write(workflow, side_effect=None):
    """A routing write that starts a run while it is in flight (the 409 after-write path)."""
    calls = []

    async def write(workflow_id, config, strict=False):
        calls.append(config)
        if len(calls) == 1:
            workflow.started_at = datetime.now(timezone.utc)
            if side_effect:
                side_effect()

    return calls, write


@pytest.mark.asyncio
async def test_a_409_after_the_history_write_deletes_the_unapplied_version(monkeypatch):
    client, workflow = _client(monkeypatch, OWNER)
    await _two_versions(workflow)
    _, write = _start_during_routing_write(workflow)
    monkeypatch.setattr(versioning, "save_notification_config", write)
    assert client.post("/workflow_versions/wf-1/restore/1").status_code == 409
    assert sorted(_MemoryStore.records["wf-1"]) == [1, 2]  # version 3 was written, then removed


@pytest.mark.asyncio
async def test_a_failed_routing_write_also_deletes_the_unapplied_version(monkeypatch):
    client, workflow = _client(monkeypatch, OWNER)
    await _two_versions(workflow)
    monkeypatch.setattr(versioning, "save_notification_config", AsyncMock(side_effect=ConnectionError("down")))
    assert client.post("/workflow_versions/wf-1/restore/1").status_code == 503
    assert sorted(_MemoryStore.records["wf-1"]) == [1, 2]


@pytest.mark.asyncio
async def test_a_failing_rollback_write_is_logged_and_the_409_still_answers(monkeypatch, caplog):
    client, workflow = _client(monkeypatch, OWNER)
    await _two_versions(workflow)
    started = {"n": 0}

    async def write(workflow_id, config, strict=False):
        started["n"] += 1
        if started["n"] == 1:
            workflow.started_at = datetime.now(timezone.utc)
        else:
            raise ConnectionError("down")

    monkeypatch.setattr(versioning, "save_notification_config", write)
    with caplog.at_level(logging.ERROR):
        response = client.post("/workflow_versions/wf-1/restore/1")
    assert response.status_code == 409
    assert any("rollback of notification routing FAILED" in r.getMessage() for r in caplog.records)
    assert sorted(_MemoryStore.records["wf-1"]) == [1, 2]


@pytest.mark.asyncio
async def test_a_rollback_never_clobbers_a_newer_notification_edit(monkeypatch):
    client, workflow = _client(monkeypatch, OWNER)
    await _two_versions(workflow)
    newer = object()

    def newer_edit():
        workflow.notification_config = newer

    calls, write = _start_during_routing_write(workflow, newer_edit)
    monkeypatch.setattr(versioning, "save_notification_config", write)
    assert client.post("/workflow_versions/wf-1/restore/1").status_code == 409
    assert calls[-1] is newer  # the rollback re-persisted the live config, not the stale pre-restore copy


@pytest.mark.asyncio
async def test_a_notification_edit_waits_for_a_restore_in_flight(monkeypatch):
    _, workflow = _client(monkeypatch, OWNER)
    await _two_versions(workflow)
    gate, entered, order = asyncio.Event(), asyncio.Event(), []

    async def write(workflow_id, config, strict=False):
        order.append("restore")
        entered.set()
        await gate.wait()

    async def edit_write(workflow_id, config, strict=False):
        order.append("edit")

    monkeypatch.setattr(versioning, "save_notification_config", write)
    monkeypatch.setattr(routes, "save_notification_config", edit_write)
    restore = asyncio.create_task(versioning.restore_definition(workflow, _MemoryStore.records["wf-1"][1].data, 1))
    await entered.wait()
    edit = asyncio.create_task(routes._apply_notification_edit("wf-1", routes.NotificationConfigRequest(), OWNER))
    for _ in range(10):
        await asyncio.sleep(0)
    assert order == ["restore"] and not edit.done()  # the edit is parked on the workflow lock
    gate.set()
    await asyncio.gather(restore, edit)
    assert order == ["restore", "edit"]


@pytest.mark.asyncio
async def test_a_cancelled_restore_deletes_its_unapplied_version(monkeypatch):
    _, workflow = _client(monkeypatch, OWNER)
    await _two_versions(workflow)
    entered, writes = asyncio.Event(), []

    async def write(workflow_id, config, strict=False):
        writes.append(config)
        if len(writes) > 1:
            return  # the cancel's own rollback of the routing must be able to finish
        entered.set()
        await asyncio.Event().wait()  # the first write never returns: the request is cancelled here

    monkeypatch.setattr(versioning, "save_notification_config", write)
    restore = asyncio.create_task(versioning.restore_definition(workflow, _MemoryStore.records["wf-1"][1].data, 1))
    await entered.wait()
    restore.cancel()
    with pytest.raises(asyncio.CancelledError):
        await restore
    assert sorted(_MemoryStore.records["wf-1"]) == [1, 2]
    assert not versioning.workflow_lock("wf-1").locked()


def test_a_lock_is_evicted_only_when_free():
    lock = versioning.workflow_lock("wf-evict")
    assert versioning.workflow_lock("wf-evict") is lock
    versioning.evict_workflow_lock("wf-evict")
    assert versioning.workflow_lock("wf-evict") is not lock


@pytest.mark.asyncio
async def test_a_held_or_awaited_lock_survives_eviction():
    lock = versioning.workflow_lock("wf-held")
    released = asyncio.Event()
    waiter_queued = asyncio.Event()

    async def holder():
        async with versioning.hold_workflow_lock("wf-held"):
            await released.wait()

    async def waiter():
        waiter_queued.set()
        async with versioning.hold_workflow_lock("wf-held"):
            versioning.evict_workflow_lock("wf-held")  # held: kept
            assert versioning.workflow_lock("wf-held") is lock

    first = asyncio.create_task(holder())
    await asyncio.sleep(0)
    second = asyncio.create_task(waiter())
    await waiter_queued.wait()
    versioning.evict_workflow_lock("wf-held")  # held and awaited: kept
    released.set()
    await asyncio.gather(first, second)
    assert versioning.workflow_lock("wf-held") is not lock  # the eviction asked for while held ran at the last release
    assert "wf-held" not in versioning._EVICT_PENDING
