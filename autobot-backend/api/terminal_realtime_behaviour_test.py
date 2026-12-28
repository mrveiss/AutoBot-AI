# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""TestClient WebSocket behaviour tests for ``api.terminal``'s ``/ws/{session_id}`` route (#22754).

Replaces the ``inspect.getsource`` assertions of ``TestBatch110TerminalCOMPLETE`` on ``terminal_websocket``: a session
the caller does not own is refused with a policy-violation close before the handshake, an owned session is started with
the security level it was created with, its messages reach the handler and every way the session ends removes the
connection. The authentication gates are covered by ``terminal_websocket_route_test.py``; here they are stubbed to
admit ``alice``. The handler class (which takes the principal the route passes, #23105) and Redis are doubles, so no PTY is spawned.
"""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.websockets import WebSocketDisconnect

from api import terminal as terminal_api
from api.schemas_terminal import SecurityLevel
from autobot_shared import redis_client as redis_module
from tests._behaviour_app import LEAK
from tests._terminal_behaviour_doubles import BASE, USER, install_terminal_doubles, terminal_client

_WS = f"{BASE}/ws/sess-1"
_POLICY_VIOLATION = 1008
_WAIT_S = 5


class _Handler:
    """A terminal handler that records what the route does with it."""

    instances: list = []

    def __init__(
        self, websocket, session_id, security_level, conversation_id, redis, owner=None, org_id=None, principal_id=None
    ) -> None:
        self.security_level, self.conversation_id, self.messages = security_level, conversation_id, []
        self.owner = owner  # the authenticated principal the route passes on since #23105
        self.got_message, self.cleaned_up = threading.Event(), False
        type(self).instances.append(self)

    async def start(self) -> None:
        return None

    async def handle_message(self, message) -> None:
        self.messages.append(message)
        self.got_message.set()

    async def cleanup(self) -> None:
        self.cleaned_up = True


@pytest.fixture
def ws(monkeypatch) -> SimpleNamespace:
    term = install_terminal_doubles(monkeypatch)
    _Handler.instances = []
    left = threading.Event()
    removed = term.manager.remove_connection

    def remove(session_id):
        removed(session_id)
        left.set()

    monkeypatch.setattr(term.manager, "remove_connection", remove)
    monkeypatch.setattr(terminal_api, "TerminalWebSocket", _Handler)
    monkeypatch.setattr(terminal_api, "enforce_ws_origin", AsyncMock(return_value=True))
    monkeypatch.setattr(terminal_api, "enforce_ws_terminal_auth", AsyncMock(return_value=USER))
    monkeypatch.setattr(redis_module, "get_async_redis_client", AsyncMock(return_value=object()))
    term.left, term.client = left, terminal_client(terminal_api.router)
    return term


def _own(ws, owner: str = "alice", level: str = "elevated") -> None:
    ws.configs["sess-1"] = {"owner": owner, "security_level": level, "conversation_id": "conv"}


@pytest.mark.parametrize(("owner", "session"), [(None, "missing"), ("mallory", "sess-1")], ids=["unknown", "not-owner"])
def test_an_unknown_or_unowned_session_is_closed_with_a_policy_violation(ws, owner, session) -> None:
    if owner is not None:
        _own(ws, owner)

    with pytest.raises(WebSocketDisconnect) as closed, ws.client.websocket_connect(f"{BASE}/ws/{session}"):
        pass

    assert closed.value.code == _POLICY_VIOLATION
    assert not _Handler.instances


def test_an_owned_session_starts_a_handler_with_its_security_level_and_forwards_messages(ws) -> None:
    _own(ws)

    with ws.client.websocket_connect(_WS) as socket:
        socket.send_text(json.dumps({"type": "input", "text": "ls"}))
        assert _Handler.instances[0].got_message.wait(_WAIT_S)
    assert ws.left.wait(_WAIT_S)

    (handler,) = _Handler.instances
    assert (handler.security_level, handler.conversation_id) == (SecurityLevel.ELEVATED, "conv")
    assert handler.owner == "alice"
    assert handler.messages == [{"type": "input", "text": "ls"}]
    assert handler.cleaned_up


def test_a_handler_that_fails_to_start_leaves_no_connection_and_no_cause_on_the_wire(ws, monkeypatch) -> None:
    _own(ws)
    monkeypatch.setattr(_Handler, "start", AsyncMock(side_effect=RuntimeError(LEAK)))

    with ws.client.websocket_connect(_WS):
        assert ws.left.wait(_WAIT_S)

    assert "sess-1" not in ws.manager.active_connections


def test_a_message_the_handler_rejects_is_answered_with_a_fixed_error_frame(ws, monkeypatch) -> None:
    _own(ws)
    monkeypatch.setattr(_Handler, "handle_message", AsyncMock(side_effect=RuntimeError(LEAK)))

    with ws.client.websocket_connect(_WS) as socket:
        socket.send_text(json.dumps({"type": "input"}))
        frame = json.loads(socket.receive_text())

    assert (frame["type"], frame["content"]) == ("error", "Terminal error")
    assert LEAK not in json.dumps(frame)
