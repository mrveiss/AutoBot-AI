# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Doubles and the patching shared by the ``api.advanced_control`` behaviour tests (#22754).

One set of collaborators for ``advanced_control_behaviour_test.py`` and ``advanced_control_system_behaviour_test.py``,
patched in at the names ``api/advanced_control.py`` uses, so no test reaches a VNC server, the takeover manager's Redis,
the task tracker or the emergency-stop service. The admin gate is an overridden dependency.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from fastapi import HTTPException

from api import advanced_control as control_api
from api import desktop_page_availability
from tests._behaviour_app import behaviour_client, build_app

#: Where the advanced-control router is mounted in these tests.
BASE = "/api/advanced-control"
STREAM = {
    "session_id": "stream-1",
    "vnc_port": 5901,
    "novnc_port": 6081,
    "display": ":1",
    "vnc_url": "vnc-url-1",
    "web_url": "web-url-1",
    "websocket_endpoint": "/ws/desktop/stream-1",
}
EMERGENCY = {
    "success": True,
    "message": "stopped",
    "takeover_request_id": "req-9",
    "tasks_paused": ["t1"],
    "durable": True,
}


def _desktop() -> SimpleNamespace:
    vnc = SimpleNamespace(
        list_active_sessions=Mock(return_value=[{"session_id": "stream-1"}]),
        vnc_available=True,
        novnc_available=True,
        active_sessions={"stream-1": object()},
    )
    return SimpleNamespace(
        vnc_manager=vnc,
        create_streaming_session=AsyncMock(return_value=dict(STREAM)),
        terminate_streaming_session=AsyncMock(return_value=True),
        get_system_capabilities=Mock(return_value={"vnc": True, "max_sessions": 4}),
        handle_websocket_client=AsyncMock(),
    )


def _takeover() -> SimpleNamespace:
    return SimpleNamespace(
        request_takeover=AsyncMock(return_value="req-1"),
        approve_takeover=AsyncMock(return_value="sess-1"),
        execute_takeover_action=AsyncMock(return_value={"clicked": True}),
        pause_takeover_session=AsyncMock(return_value=True),
        resume_takeover_session=AsyncMock(return_value=True),
        complete_takeover_session=AsyncMock(return_value=True),
        get_pending_requests=AsyncMock(return_value=[{"request_id": "req-1"}]),
        get_active_sessions=AsyncMock(return_value=[{"session_id": "sess-1"}, {"session_id": "sess-2"}]),
        get_system_status=AsyncMock(return_value={"active": 2, "pending": 1}),
        _paused_count=AsyncMock(return_value=3),
    )


def install_advanced_control_doubles(monkeypatch) -> SimpleNamespace:
    """Replace the streaming manager, takeover manager, task tracker and emergency stop; return the doubles."""
    outputs = Mock()

    @asynccontextmanager
    async def track_task(*args, **kwargs):
        yield SimpleNamespace(set_outputs=outputs)

    tracker = SimpleNamespace(track_task=Mock(side_effect=track_task), outputs=outputs)
    ns = SimpleNamespace(
        desktop=_desktop(),
        takeover=_takeover(),
        tracker=tracker,
        emergency=AsyncMock(return_value=dict(EMERGENCY)),
    )
    monkeypatch.setattr(control_api, "get_desktop_streaming", lambda: ns.desktop)
    monkeypatch.setattr(control_api, "get_takeover_manager", lambda: ns.takeover)
    monkeypatch.setattr(control_api, "get_task_tracker", lambda: tracker)
    monkeypatch.setattr(control_api, "execute_emergency_stop", ns.emergency)
    monkeypatch.setattr(desktop_page_availability, "probe_vnc_status", AsyncMock(return_value={"accessible": True}))
    return ns


def control_client(*, admin: bool = True):
    """A client for the router; ``admin=False`` makes the admin gate refuse with a 403."""

    def refuse():
        raise HTTPException(status_code=403, detail="Admin access required")

    gate = (lambda: True) if admin else refuse
    return behaviour_client(
        build_app(
            control_api.router,
            BASE,
            {control_api.check_admin_permission: gate, control_api.require_ws_desktop: lambda: None},
        )
    )
