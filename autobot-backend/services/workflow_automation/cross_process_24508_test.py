# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The owner of a workflow is recognised, and told, by a process that does not hold it (#24508).

Two real managers stand for two processes that share one fakeredis: ``holder`` keeps the workflow in
its memory, ``other`` serves the sockets and does not. The last test is a company activity row published
by a process that only publishes, as a task worker does.
"""

import uuid
from contextlib import asynccontextmanager
from unittest.mock import ANY, AsyncMock, MagicMock

import fakeredis
import pytest
from starlette.websockets import WebSocketState

import live_event_manager as bus_module
from api import live_events
from autobot_shared.eventually import eventually
from live_event_manager import LiveEventManager
from llc.models.activity import ActorType
from llc.models.enums import ActivityEventType
from llc.services import activity_log
from testkit.fake_async_session import FakeAsyncSession
from testkit.redis_standin import hand_out

from . import live_progress
from . import manager as manager_module
from . import owner_record, routes
from .manager import WorkflowAutomationManager
from .models import ActiveWorkflow, WorkflowStep

SESSION = "session_1"
ALICE = {"username": "alice", "user_id": "u-alice", "role": "user"}
BOB = {"username": "bob", "user_id": "u-bob", "role": "user"}
ADMIN = {"username": "root", "user_id": "u-root", "role": "admin"}
COMMAND = "systemctl restart nginx"
NOTICE = {
    "type": "step_confirmation_required",
    "workflow_id": "wf-1",
    "step_id": "s1",
    "step_data": {"description": "Restart service", "command": COMMAND},
}


def _workflow(owner_id="u-alice"):
    step = WorkflowStep(step_id="s1", command=COMMAND, description="Restart service")
    return ActiveWorkflow(
        workflow_id="wf-1", name="n", description="d", session_id=SESSION, steps=[step], owner_id=owner_id
    )


def _socket():
    socket = MagicMock()
    socket.client_state = WebSocketState.CONNECTED
    socket.frames = []
    socket.send_json = AsyncMock(side_effect=socket.frames.append)
    return socket


@pytest.fixture
def redis(monkeypatch):
    client = fakeredis.FakeAsyncRedis(decode_responses=True)
    hand_out(monkeypatch, client, owner_record)
    return client


@pytest.fixture
def other(redis):
    """The process the socket is on: its automation service holds no workflow."""
    routes.get_workflow_manager.set_for_test(WorkflowAutomationManager())
    yield
    routes.get_workflow_manager.reset()


@pytest.fixture
def grants_everything(monkeypatch):
    """A permission store that grants everything: a recorded owner must not be overruled by it."""
    service = MagicMock()
    service.check_permission = AsyncMock(return_value=True)
    monkeypatch.setattr(live_events, "WorkflowPermissionService", lambda _session: service)

    @asynccontextmanager
    async def session():
        yield MagicMock()

    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: session)
    return service


async def _may_subscribe(user):
    return await live_events._authorize_resource_channel("workflow:wf-1", user)


async def test_the_owner_may_subscribe_on_another_process_and_nobody_else(other, redis, grants_everything):
    await owner_record.record_workflow_owner("wf-1", "u-alice")

    assert await _may_subscribe(ALICE) is True
    assert await _may_subscribe(BOB) is False
    assert await _may_subscribe(ADMIN) is True
    grants_everything.check_permission.assert_not_awaited()
    assert await redis.get("autobot:workflow:owner:wf-1") == "u-alice"
    assert await redis.ttl("autobot:workflow:owner:wf-1") > 0


async def test_a_workflow_without_an_owner_is_for_administrators(other, grants_everything):
    await owner_record.record_workflow_owner("wf-1", None)

    assert await _may_subscribe(ALICE) is False


async def test_an_unreadable_record_means_no(other, redis, grants_everything, monkeypatch):
    monkeypatch.setattr(redis, "get", AsyncMock(side_effect=ConnectionError("down")))

    assert await _may_subscribe(ALICE) is False
    grants_everything.check_permission.assert_not_awaited()


async def test_an_id_without_a_record_is_still_decided_by_the_permission_rows(other, grants_everything):
    assert await _may_subscribe(ALICE) is True
    grants_everything.check_permission.assert_awaited_once_with("u-alice", "wf-1", "view")


async def test_creating_a_workflow_records_its_owner(redis, monkeypatch):
    monkeypatch.setattr(manager_module, "record_version", AsyncMock())
    step = WorkflowStep(step_id="s1", command=COMMAND, description="Restart service")

    workflow_id = await WorkflowAutomationManager().create_automated_workflow(
        "n", "d", [step], SESSION, owner_id="u-alice"
    )

    assert await owner_record.recorded_workflow_owner(workflow_id) == "u-alice"


async def test_creating_a_workflow_has_its_record_renewed_at_each_ping(redis, monkeypatch):
    monkeypatch.setattr(manager_module, "record_version", AsyncMock())
    manager = WorkflowAutomationManager()
    manager.messenger.relay = MagicMock()
    step = WorkflowStep(step_id="s1", command=COMMAND, description="Restart service")

    await manager.create_automated_workflow("n", "d", [step], SESSION, owner_id="u-alice")

    manager.messenger.relay.every_ping.assert_called_once_with("workflow-owners", manager._owner_records.renew)


@asynccontextmanager
async def _linked_processes(redis):
    """A holder of ``wf-1`` and another process, both listening."""

    async def connect():
        return redis

    buses, managers = [LiveEventManager(), LiveEventManager()], [WorkflowAutomationManager() for _ in range(2)]
    try:
        for bus, manager in zip(buses, managers):
            bus.relay.redis = connect
            bus.relay.start()
            manager.messenger.relay = bus.relay
        await eventually(lambda: all(bus.relay.listening for bus in buses))
        managers[0].active_workflows["wf-1"] = _workflow()
        yield managers
    finally:
        for bus in buses:
            await bus.shutdown()


async def test_a_notice_reaches_the_owners_socket_on_another_process(redis):
    async with _linked_processes(redis) as [holder, other_process]:
        socket = _socket()
        other_process.messenger.claim_session(SESSION, socket, "alice", ALICE)

        assert await holder.messenger.send_message(SESSION, NOTICE) is False  # not on this process
        await holder.messenger.drain()
        await eventually(lambda: socket.frames)

        assert socket.frames == [{**NOTICE, "step_data": {"description": "Restart service"}, "notice_id": ANY}]


async def test_a_foreign_user_on_another_process_is_sent_nothing(redis):
    async with _linked_processes(redis) as [holder, other_process]:
        socket = _socket()
        other_process.messenger.claim_session(SESSION, socket, "bob", BOB)
        received = []
        deliver = other_process.messenger.deliver_relayed
        other_process.messenger.relay.on("workflow_notice", lambda n: (deliver(n), received.append(n)))

        await holder.messenger.send_message(SESSION, NOTICE)
        await holder.messenger.drain()
        await eventually(lambda: received)
        await other_process.messenger.drain()

        assert socket.frames == []


async def test_without_a_redis_client_the_permission_rows_decide(other, monkeypatch, grants_everything):
    hand_out(monkeypatch, None, owner_record)

    assert await owner_record.recorded_workflow_owner("wf-1") is None
    assert await _may_subscribe(ALICE) is True
    grants_everything.check_permission.assert_awaited_once_with("u-alice", "wf-1", "view")


async def test_a_live_event_writes_the_owner_record(redis, monkeypatch):
    monkeypatch.setattr(live_progress, "publish_event", AsyncMock())
    progress = live_progress.WorkflowLiveProgress()

    progress.announce(_workflow(), "workflow_completed")
    await progress.drain()

    assert await owner_record.recorded_workflow_owner("wf-1") == "u-alice"


async def test_a_held_workflow_keeps_its_record_however_long_nothing_happens(redis):
    holder = WorkflowAutomationManager()
    holder.active_workflows["wf-1"] = _workflow()
    renewal = owner_record.OwnerRecordRenewal(holder)
    await renewal.renew()
    await redis.delete("autobot:workflow:owner:wf-1")

    await renewal.renew()
    assert await owner_record.recorded_workflow_owner("wf-1") is None  # not due yet
    renewal._due = 0.0
    await renewal.renew()

    assert await owner_record.recorded_workflow_owner("wf-1") == "u-alice"


async def test_a_notice_for_a_socket_released_meanwhile_goes_nowhere():
    messenger = WorkflowAutomationManager().messenger
    socket = _socket()
    messenger.claim_session(SESSION, socket, "alice", ALICE)
    messenger.release_session(SESSION, socket)

    messenger.deliver_relayed({"session_id": SESSION, "owner_id": "u-alice", "frame": {"type": "workflow_paused"}})
    await messenger.drain()

    assert socket.frames == []


async def test_a_page_that_reconnected_elsewhere_gets_the_notice_there_too(redis):
    async with _linked_processes(redis) as [holder, other_process]:
        former, current = _socket(), _socket()
        holder.messenger.claim_session(SESSION, former, "alice", ALICE)
        other_process.messenger.claim_session(SESSION, current, "alice", ALICE)

        assert await holder.messenger.send_message(SESSION, NOTICE) is True
        await holder.messenger.drain()
        await eventually(lambda: current.frames)

        assert current.frames[0]["notice_id"] == former.frames[0]["notice_id"]


async def test_an_activity_row_of_a_task_worker_reaches_the_company_channel(redis, monkeypatch):
    company, item = str(uuid.uuid4()), str(uuid.uuid4())
    backend, worker = LiveEventManager(), LiveEventManager()  # the worker never starts a listener
    backend.relay.redis = worker.relay.redis = AsyncMock(return_value=redis)
    monkeypatch.setattr(bus_module, "get_live_event_manager", lambda: worker)
    monkeypatch.setattr(activity_log, "get_async_redis_client", AsyncMock(return_value=None))
    socket = _socket()
    backend.relay.start()
    try:
        await eventually(lambda: backend.relay.listening)
        await backend.subscribe(socket, f"company:{company}")

        await activity_log.LLCActivityLogService().record(
            FakeAsyncSession(assign_ids=uuid.uuid4),
            company_id=company,
            actor_type=ActorType.SYSTEM,
            actor_id=None,
            event_type=ActivityEventType.WORK_ITEM_UPDATED,
            entity_type="work_item",
            entity_id=item,
        )
        await eventually(lambda: socket.frames)
    finally:
        await backend.shutdown()

    [frame] = socket.frames
    assert (frame["channel"], frame["event_type"]) == (f"company:{company}", "llc:activity_created")
    assert (frame["payload"]["company_id"], frame["payload"]["entity_id"]) == (company, item)
    assert worker.relay.origin != backend.relay.origin
