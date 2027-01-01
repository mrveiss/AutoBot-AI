# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An operation's progress reaches the viewers of that operation, and nothing they do holds it up (#24122).

The manager, the operation manager and the progress tracker are the real ones, in memory. Only the sockets are
stood in for, and the task tracker that writes to Redis.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from fastapi import HTTPException

from api import long_running_operations as lro
from utils.long_running_operations_framework import OperationCheckpoint, OperationStatus, OperationType
from utils.operation_timeout_integration import OperationIntegrationManager


class _Viewer:
    """A socket that keeps what it is sent. ``stuck`` never finishes a send, ``broken`` fails it."""

    def __init__(self, *, stuck: bool = False, broken: bool = False) -> None:
        self.stuck, self.broken = stuck, broken
        self.got: list[dict] = []
        self.closed_with: int | None = None

    async def send_json(self, message: dict) -> None:
        if self.stuck:
            await asyncio.Event().wait()
        if self.broken:
            raise RuntimeError("socket is closed")
        self.got.append(message)

    async def receive_text(self) -> str:
        return await asyncio.Event().wait()

    async def close(self, code: int = 1000) -> None:
        self.closed_with = code

    def statuses(self) -> list[str]:
        return [message["data"]["status"] for message in self.got]


@pytest_asyncio.fixture
async def manager():
    integration = OperationIntegrationManager()
    with (
        patch("utils.operation_timeout_integration.get_async_redis_client", new=AsyncMock(return_value=None)),
        patch("task_execution_tracker.get_task_tracker", return_value=MagicMock(update_progress=AsyncMock())),
    ):
        await integration.initialize()
        try:
            yield integration
        finally:
            await integration.shutdown()


async def _until(true, within: float = 5.0) -> None:
    async def poll() -> None:
        while not true():
            await asyncio.sleep(0.01)

    await asyncio.wait_for(poll(), timeout=within)


async def _start(manager, go: asyncio.Event, *, fails: bool = False) -> str:
    """Queue an operation that waits for *go*, reports one step and ends."""

    async def work(context):
        await go.wait()
        await context.update_progress("half way", 1, 2)
        if fails:
            raise RuntimeError("it broke")

    return await manager.operation_manager.create_operation(
        operation_type=OperationType.CODE_ANALYSIS,
        name="job",
        description="job",
        operation_function=work,
        metadata={"created_by": "alice"},
    )


@pytest.mark.asyncio
async def test_progress_and_the_end_reach_every_viewer_of_that_operation_and_no_other(manager) -> None:
    go, never = asyncio.Event(), asyncio.Event()
    watched, other = await _start(manager, go), await _start(manager, never)
    first, second, elsewhere = _Viewer(), _Viewer(), _Viewer()
    manager.connect_viewer(watched, first)
    manager.connect_viewer(watched, second)
    manager.connect_viewer(other, elsewhere)

    go.set()
    await _until(lambda: "completed" in first.statuses() and "completed" in second.statuses())

    assert first.statuses() == ["running", "completed"]
    assert [message["type"] for message in second.got] == ["progress_update"] * 2
    assert (first.got[0]["data"]["progress"], first.got[0]["data"]["current_step"]) == (50.0, "half way")
    assert "created_by" not in first.got[0]["data"]["context"]
    assert {message["data"]["operation_id"] for message in elsewhere.got} <= {other}


@pytest.mark.asyncio
async def test_a_failure_is_the_last_message(manager) -> None:
    go = asyncio.Event()
    operation_id = await _start(manager, go, fails=True)
    viewer = _Viewer()
    manager.connect_viewer(operation_id, viewer)

    go.set()
    await _until(lambda: "failed" in viewer.statuses())

    assert viewer.statuses() == ["running", "failed"]


@pytest.mark.asyncio
async def test_a_cancellation_is_announced(manager) -> None:
    operation_id = await _start(manager, asyncio.Event())
    viewer = _Viewer()
    manager.connect_viewer(operation_id, viewer)

    assert await manager.operation_manager.cancel_operation(operation_id)
    await _until(lambda: viewer.got)

    assert viewer.statuses() == ["cancelled"]


@pytest.mark.asyncio
async def test_a_viewer_that_stops_reading_holds_up_neither_the_operation_nor_the_others(manager) -> None:
    go = asyncio.Event()
    operation_id = await _start(manager, go)
    stuck, reading = _Viewer(stuck=True), _Viewer()
    manager.connect_viewer(operation_id, stuck)
    manager.connect_viewer(operation_id, reading)

    go.set()
    operation = await manager.operation_manager.get_operation(operation_id)
    await _until(lambda: operation.status == OperationStatus.COMPLETED and len(reading.got) == 2, within=2.0)

    assert stuck.got == []


@pytest.mark.asyncio
async def test_a_viewer_whose_send_fails_is_forgotten_and_closed(manager) -> None:
    go = asyncio.Event()
    operation_id = await _start(manager, go)
    gone, reading = _Viewer(broken=True), _Viewer()
    manager.connect_viewer(operation_id, gone)
    manager.connect_viewer(operation_id, reading)

    go.set()
    await _until(lambda: gone.closed_with is not None and len(reading.got) == 2)

    assert list(manager.websocket_connections[operation_id].values()) == [reading]


@pytest.mark.asyncio
async def test_the_served_socket_sends_the_state_then_the_updates_and_is_forgotten(manager, monkeypatch) -> None:
    """Who may open the socket is tested in ``ws_auth_17009_test``; here the caller is let in."""
    monkeypatch.setattr(lro, "operation_integration_manager", manager)
    monkeypatch.setattr(lro, "_OPERATIONS_AVAILABLE", True)
    monkeypatch.setattr(lro, "open_authenticated_ws", AsyncMock(return_value={"username": "alice"}))
    go = asyncio.Event()
    operation_id = await _start(manager, go)
    socket = _Viewer()
    served = asyncio.create_task(lro.websocket_progress_updates(socket, operation_id))
    await _until(lambda: socket.got)

    go.set()
    await _until(lambda: "completed" in socket.statuses())
    served.cancel()
    await asyncio.gather(served, return_exceptions=True)

    assert [message["type"] for message in socket.got] == ["current_progress", "progress_update", "progress_update"]
    assert operation_id not in manager.websocket_connections


@pytest.mark.asyncio
async def test_the_list_counts_each_state(manager) -> None:
    states = [OperationStatus.RUNNING, OperationStatus.COMPLETED, OperationStatus.FAILED, OperationStatus.TIMEOUT]
    for status in states:
        operation_id = await _start(manager, asyncio.Event())
        (await manager.operation_manager.get_operation(operation_id)).status = status

    listed = await lro.list_operations(manager=manager, current_user={"username": "alice", "role": "user"})

    counts = [listed[key] for key in ("total_count", "active_count", "completed_count", "failed_count")]
    assert counts == [4, 1, 1, 2]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ended",
    [OperationStatus.COMPLETED, OperationStatus.FAILED, OperationStatus.CANCELLED, OperationStatus.TIMEOUT],
    ids=lambda status: status.value,
)
async def test_cancelling_an_ended_operation_changes_nothing(manager, ended: OperationStatus) -> None:
    operation_id = await _start(manager, asyncio.Event())
    operation = await manager.operation_manager.get_operation(operation_id)
    operation.status = ended
    viewer = _Viewer()
    manager.connect_viewer(operation_id, viewer)

    with pytest.raises(HTTPException) as refused:
        await lro.cancel_operation(operation_id, manager=manager, current_user={"username": "alice", "role": "user"})

    assert refused.value.status_code == 404
    assert (operation.status, viewer.got) == (ended, [])


@pytest.mark.asyncio
async def test_a_resumed_operation_runs(manager) -> None:
    go = asyncio.Event()
    go.set()
    operation_id = await _start(manager, go)
    original = await manager.operation_manager.get_operation(operation_id)
    await _until(lambda: original.status == OperationStatus.COMPLETED)
    checkpoint = OperationCheckpoint(
        checkpoint_id="c-1",
        operation_id=operation_id,
        checkpoint_time=datetime.now(tz=timezone.utc),
        progress_percent=40.0,
        state_data={},
    )
    manager.operation_manager.checkpoint_manager.load_checkpoint = AsyncMock(return_value=checkpoint)

    resumed_id = await manager.operation_manager.resume_operation("c-1")
    resumed = await manager.operation_manager.get_operation(resumed_id)

    await _until(lambda: resumed.status == OperationStatus.COMPLETED)
