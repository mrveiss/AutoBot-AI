# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Restore compensation, lock ownership and version numbering of the workflow history (#20711).

Shares the in-memory store and client helpers of ``versioning_test``.
"""

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest

from services.workflow_versioning import WorkflowVersionStore

from . import manager as manager_module
from . import versioning
from .versioning_test import memory_store  # noqa: F401  (autouse fixture)
from .versioning_test import (
    OWNER,
    _client,
    _MemoryStore,
    _step,
    _two_versions,
)

# ---- review follow-ups on restore compensation (#20711) ---------------------------------------


@pytest.mark.asyncio
async def test_a_failed_rollback_write_is_retried_and_the_previous_routing_is_stored(monkeypatch):
    client, workflow = _client(monkeypatch, OWNER)
    await _two_versions(workflow)
    monkeypatch.setattr(versioning, "ROLLBACK_RETRY_DELAY_SECONDS", 0)
    stored, calls = {}, {"n": 0}

    async def write(workflow_id, config, strict=False):
        calls["n"] += 1
        if calls["n"] == 1:  # the candidate is persisted, and a run starts meanwhile
            stored["routing"] = config
            workflow.started_at = datetime.now(timezone.utc)
        elif calls["n"] == 2:
            raise ConnectionError("down")
        else:
            stored["routing"] = config

    monkeypatch.setattr(versioning, "save_notification_config", write)
    assert client.post("/workflow_versions/wf-1/restore/1").status_code == 409
    assert stored["routing"] is workflow.notification_config  # the retry put the live routing back


@pytest.mark.asyncio
async def test_a_cancelled_restore_finishes_its_routing_rollback_before_the_lock_is_released(monkeypatch):
    _, workflow = _client(monkeypatch, OWNER)
    await _two_versions(workflow)
    rollback_started, rollback_gate, calls, done = (asyncio.Event(), asyncio.Event(), {"n": 0}, [])

    async def write(workflow_id, config, strict=False):
        calls["n"] += 1
        if calls["n"] == 1:
            workflow.started_at = datetime.now(timezone.utc)
            return
        rollback_started.set()
        await rollback_gate.wait()
        done.append(config)

    monkeypatch.setattr(versioning, "save_notification_config", write)
    restore = asyncio.create_task(versioning.restore_definition(workflow, _MemoryStore.records["wf-1"][1].data, 1))
    await rollback_started.wait()
    restore.cancel()
    for _ in range(10):
        await asyncio.sleep(0)
    assert versioning.workflow_lock("wf-1").locked() and not restore.done()  # still compensating
    rollback_gate.set()
    with pytest.raises(asyncio.CancelledError):
        await restore
    assert done == [workflow.notification_config]
    assert not versioning.workflow_lock("wf-1").locked()


@pytest.mark.asyncio
async def test_a_workflow_finished_during_the_history_write_answers_the_finished_code(monkeypatch):
    client, workflow = _client(monkeypatch, OWNER)
    await _two_versions(workflow)
    real_save = _MemoryStore.save_version

    async def save_then_finish(self, workflow_id, data, notes=""):
        workflow.completed_at = datetime.now(timezone.utc)
        return await real_save(self, workflow_id, data, notes)

    monkeypatch.setattr(_MemoryStore, "save_version", save_then_finish)
    response = client.post("/workflow_versions/wf-1/restore/1")
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == versioning.RESTORE_FINISHED_CODE


@pytest.mark.asyncio
async def test_a_history_write_error_during_restore_is_a_503(monkeypatch):
    client, workflow = _client(monkeypatch, OWNER)
    await _two_versions(workflow)
    monkeypatch.setattr(_MemoryStore, "save_version", AsyncMock(side_effect=ConnectionError("down")))
    assert client.post("/workflow_versions/wf-1/restore/1").status_code == 503


@pytest.mark.asyncio
async def test_the_initial_version_is_recorded_under_the_workflow_lock(monkeypatch):
    seen = []

    async def record(workflow, notes, definition=None):
        seen.append(versioning.workflow_lock(workflow.workflow_id).locked())

    monkeypatch.setattr(manager_module, "record_version", record)
    monkeypatch.setattr(
        manager_module.WorkflowAutomationManager, "__init__", lambda self: setattr(self, "active_workflows", {})
    )
    manager = manager_module.WorkflowAutomationManager()
    await manager.create_automated_workflow("n", "d", [_step("step_1")], "s-1", owner_id="u-alice")
    assert seen == [True]


class _FakeRedis:
    """Just the commands the real store uses, so numbering and the partial-write compensation run for real."""

    def __init__(self, fail_zadd=False, zadd_applies=False):
        self.kv, self.zset, self.fail_zadd, self.zadd_applies = {}, {}, fail_zadd, zadd_applies

    async def set(self, key, value):
        self.kv[key] = value

    async def get(self, key):
        return self.kv.get(key)

    async def delete(self, key):
        return 1 if self.kv.pop(key, None) is not None else 0

    async def zadd(self, key, mapping):
        if self.fail_zadd:
            if self.zadd_applies:  # a timeout after the server applied it
                self.zset.setdefault(key, {}).update(mapping)
            raise ConnectionError("down")
        self.zset.setdefault(key, {}).update(mapping)

    async def zrem(self, key, member):
        self.zset.get(key, {}).pop(member, None)

    async def zrevrange(self, key, start, stop):
        members = sorted(self.zset.get(key, {}), key=lambda m: int(m), reverse=True)
        return members[start : (None if stop == -1 else stop + 1)]


@pytest.mark.asyncio
async def test_a_deleted_newest_version_number_is_never_reissued(monkeypatch):
    fake = _FakeRedis()
    monkeypatch.setattr("services.workflow_versioning.get_async_redis_client", AsyncMock(return_value=fake))
    store = WorkflowVersionStore()
    assert [await store.save_version("wf-x", {}) for _ in range(3)] == [1, 2, 3]
    assert await store.delete_version("wf-x", 3)
    assert await store.save_version("wf-x", {}) == 4


@pytest.mark.asyncio
async def test_a_history_write_that_fails_after_the_record_leaves_no_record(monkeypatch):
    fake = _FakeRedis(fail_zadd=True)
    monkeypatch.setattr("services.workflow_versioning.get_async_redis_client", AsyncMock(return_value=fake))
    with pytest.raises(ConnectionError):
        await WorkflowVersionStore().save_version("wf-x", {})
    assert fake.kv == {}
    assert await WorkflowVersionStore().get_version("wf-x", 1) is None


@pytest.mark.asyncio
async def test_a_zadd_that_applied_before_failing_is_removed_from_the_list_too(monkeypatch):
    fake = _FakeRedis(fail_zadd=True, zadd_applies=True)
    monkeypatch.setattr("services.workflow_versioning.get_async_redis_client", AsyncMock(return_value=fake))
    with pytest.raises(ConnectionError):
        await WorkflowVersionStore().save_version("wf-x", {})
    assert fake.zset["workflow:versions:wf-x:list"] == {}


@pytest.mark.asyncio
async def test_a_cancel_during_the_first_routing_write_rolls_the_routing_back(monkeypatch):
    _, workflow = _client(monkeypatch, OWNER)
    await _two_versions(workflow)
    entered, writes = asyncio.Event(), []

    async def write(workflow_id, config, strict=False):
        writes.append(config)
        if len(writes) == 1:
            entered.set()
            await asyncio.Event().wait()  # the candidate write is in flight when the request is cancelled

    monkeypatch.setattr(versioning, "save_notification_config", write)
    restore = asyncio.create_task(versioning.restore_definition(workflow, _MemoryStore.records["wf-1"][1].data, 1))
    await entered.wait()
    restore.cancel()
    with pytest.raises(asyncio.CancelledError):
        await restore
    assert writes[-1] is workflow.notification_config  # the live routing was re-persisted


@pytest.mark.asyncio
async def test_a_compensation_that_fails_while_cancelled_still_raises_the_cancellation():
    gate = asyncio.Event()

    async def failing():
        await gate.wait()
        raise RuntimeError("boom")

    async def caller():
        await versioning._run_to_completion(failing())

    task = asyncio.create_task(caller())
    await asyncio.sleep(0)
    task.cancel()
    await asyncio.sleep(0)
    gate.set()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_deleting_a_version_that_does_not_exist_does_not_raise_the_floor(monkeypatch):
    fake = _FakeRedis()
    monkeypatch.setattr("services.workflow_versioning.get_async_redis_client", AsyncMock(return_value=fake))
    store = WorkflowVersionStore()
    assert await store.save_version("wf-x", {}) == 1
    assert not await store.delete_version("wf-x", 99)
    assert await store.save_version("wf-x", {}) == 2
