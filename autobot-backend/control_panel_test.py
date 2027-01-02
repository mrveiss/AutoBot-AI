#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Advanced control system: desktop streaming, takeover management and the control API (#23563).

Every check asserts on the result it gets. The streaming-session test starts real processes from stand-ins for the
X virtual framebuffer and the VNC server, so it needs neither installed. The control API needs an administrator login.
"""

import asyncio
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
import requests

# Add project root to Python path
sys.path.append(str(Path(__file__).parent))

from desktop_streaming_manager import DesktopStreamingManager, VNCServerManager, get_desktop_streaming
from memory import TaskPriority
from takeover_manager import TakeoverTrigger, get_takeover_manager
from tests.test_helpers import live_auth_headers, live_backend_url

desktop_streaming = get_desktop_streaming()
takeover_manager = get_takeover_manager()
REQUEST_TIMEOUT_SECONDS = 5


def _get_json(path: str):
    response = requests.get(
        live_backend_url() + "/api/advanced-control" + path,
        headers=live_auth_headers(),
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    assert response.status_code == 200, f"/api/advanced-control{path} answered {response.status_code}"
    return response.json()


def test_api_connectivity():
    """The control health endpoint answers 200 and reports a status."""
    assert _get_json("/system/health").get("status"), "the control health endpoint reports no status"


def test_desktop_streaming_capabilities():
    """The VNC manager reports its availability as booleans, and the system reports its capabilities."""
    vnc_manager = VNCServerManager()
    assert isinstance(vnc_manager.vnc_available, bool)
    assert isinstance(vnc_manager.novnc_available, bool)
    assert desktop_streaming.get_system_capabilities(), "the system reports no streaming capabilities"


async def test_stale_session_cleanup():
    """Cleaning up stale sessions reports a non-negative count."""
    assert await VNCServerManager().cleanup_stale_sessions() >= 0


def _stand_in_display_programs(directory: Path, monkeypatch) -> None:
    """Xvfb and x11vnc stand-ins, first on PATH; each stays up until it is stopped."""
    for name in ("Xvfb", "x11vnc"):
        program = directory / name
        program.write_text("#!/bin/sh\nexec sleep 60\n", encoding="utf-8")
        program.chmod(0o700)
    monkeypatch.setenv("PATH", f"{directory}{os.pathsep}{os.environ['PATH']}")


async def test_streaming_session_lifecycle(tmp_path, monkeypatch):
    """A session starts its display and VNC server processes under an id, and terminating it stops both."""
    _stand_in_display_programs(tmp_path, monkeypatch)
    streaming = DesktopStreamingManager()
    streaming.vnc_manager.novnc_available = False
    streaming._redis_available = False  # local only: no session record or event leaves this process
    monkeypatch.setattr(streaming, "start", AsyncMock())  # and no relay subscription
    spawn = AsyncMock(wraps=asyncio.create_subprocess_exec)

    with patch("desktop_streaming_manager.asyncio.create_subprocess_exec", spawn):
        session_info = await streaming.create_streaming_session(
            user_id="test_user_control", session_config={"resolution": "800x600", "depth": 16}
        )
    session_id = session_info["session_id"]
    try:
        session = streaming.vnc_manager.active_sessions[session_id]
        processes = [session["xvfb_process"], session["vnc_process"]]
        assert [call.args[0] for call in spawn.call_args_list] == ["Xvfb", "x11vnc"]
        assert [process.returncode for process in processes] == [None, None], "a started process is not running"

        assert await streaming.terminate_streaming_session(session_id) is True
        assert all(process.returncode is not None for process in processes), "a process outlived its session"
    finally:
        await streaming.vnc_manager.terminate_session(session_id)


async def test_takeover_manager():
    """A takeover is requested, listed as pending, approved, acted on and completed."""
    assert await takeover_manager.get_system_status(), "the takeover system reports no status"

    request_id = await takeover_manager.request_takeover(
        trigger=TakeoverTrigger.MANUAL_REQUEST,
        reason="Control system testing - manual takeover request",
        requesting_agent="test_agent",
        affected_tasks=["test_task_1", "test_task_2"],
        priority=TaskPriority.MEDIUM,
        timeout_minutes=5,
    )
    pending = await takeover_manager.get_pending_requests()
    assert request_id in {req["request_id"] for req in pending}, "the new request is not pending"

    session_id = await takeover_manager.approve_takeover(request_id=request_id, human_operator="test_operator_control")
    assert session_id, "approving the takeover returned no session"
    try:
        outcome = await takeover_manager.execute_takeover_action(
            session_id=session_id, action_type="approve_operation", action_data={"operation_id": "test_operation"}
        )
        assert outcome["status"] == "operation_approved", f"the operation was not approved: {outcome}"
        assert outcome["operation_id"] == "test_operation", f"another operation was approved: {outcome}"
    finally:
        completed = await takeover_manager.complete_takeover_session(
            session_id=session_id,
            resolution="Test completed successfully",
            handback_notes="Control system validation completed",
        )
    assert completed, "the takeover session was not completed"
    assert await takeover_manager.get_system_status(), "the takeover system reports no status afterwards"


@pytest.mark.parametrize("path", ["/streaming/capabilities", "/takeover/status", "/system/status"])
def test_api_endpoints(path):
    """Each control endpoint answers 200 with a non-empty body."""
    assert _get_json(path), f"/api/advanced-control{path} returned an empty body"


def test_api_info():
    """The control API root names itself, its version and its features."""
    info = _get_json("/")
    assert info["name"] and info["version"]
    assert info["features"], "the control API lists no features"


async def test_integration():
    """A task is tracked around a takeover request that is then pending under its own id."""
    from task_execution_tracker import get_task_tracker

    async with get_task_tracker().track_task(
        "Control System Integration Test",
        "Testing integration between control system components",
        agent_type="control_test",
        priority=TaskPriority.HIGH,
        inputs={"test_type": "integration", "phase": 8},
    ) as task_context:
        task_context.set_outputs(
            {
                "desktop_streaming_available": desktop_streaming.vnc_manager.vnc_available,
                "takeover_system_ready": len(await takeover_manager.get_system_status()) > 0,
                "integration_status": "success",
            }
        )

    request_id = await takeover_manager.request_takeover(
        trigger=TakeoverTrigger.USER_INTERVENTION_REQUIRED,
        reason="Desktop streaming requires user intervention",
        requesting_agent="desktop_streaming_manager",
        priority=TaskPriority.HIGH,
        timeout_minutes=10,
    )
    pending = await takeover_manager.get_pending_requests()
    assert any(req["request_id"] == request_id for req in pending), "the cross-component request is not tracked"
