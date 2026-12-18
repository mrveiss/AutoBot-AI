# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A cross-origin WebSocket handshake is refused with 1008 on the wire; the page's own origin is not (#23205 AC2).

The validator's tests (``memory/security_idor_hotfix_test.py``) assert only that ``validate_ws_origin`` raises, and
every endpoint test patches ``enforce_ws_origin`` out. This drives the real ``enforce_ws_origin`` through a real
Starlette handshake, as ``/api/voice/stream`` calls it: before ``accept``, ``return`` when it yields ``False``.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from fastapi import FastAPI, WebSocket
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from api.ws_security import enforce_ws_origin

_ALLOWLIST = ["https://app.internal"]


def _client() -> TestClient:
    app = FastAPI()

    @app.websocket("/ws")
    async def endpoint(websocket: WebSocket):
        if not await enforce_ws_origin(websocket):
            return
        await websocket.accept()
        await websocket.send_text("accepted")
        await websocket.close()

    return TestClient(app)


def _handshake(origin: str) -> str:
    with patch("config.manager.get_config_manager") as gcm:
        gcm.return_value.get_cors_origins.return_value = list(_ALLOWLIST)
        with _client().websocket_connect("/ws", headers={"origin": origin}) as ws:
            return ws.receive_text()


@pytest.mark.parametrize("origin", ["https://evil.example", "http://testserver:8443", "null"])
def test_a_cross_origin_handshake_is_closed_with_1008_before_accept(origin):
    with pytest.raises(WebSocketDisconnect) as closed:
        _handshake(origin)
    assert closed.value.code == 1008


@pytest.mark.parametrize("origin", ["http://testserver", "https://app.internal"])
def test_the_pages_own_origin_and_an_allowlisted_one_are_accepted(origin):
    """Contrast: TestClient's Host is ``testserver``, so ``http://testserver`` is same-origin."""
    assert _handshake(origin) == "accepted"
