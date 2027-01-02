#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Simplified terminal WebSocket and sessions API against a live backend (#23563).

Every check asserts on what the backend returns. A run without the internal API key or a working terminal fails
here; it does not skip.
"""

import asyncio
import getpass
import json
import time

import aiohttp
import websockets

from autobot_shared import node_proxy
from tests.test_helpers import live_backend_url

PROMPT_MESSAGES = 3
PROMPT_TIMEOUT_SECONDS = 2.0
READ_TIMEOUT_SECONDS = 1.0
COMMAND_SECONDS = 5
REQUEST_TIMEOUT_SECONDS = 5


def _internal_api_key_headers() -> dict[str, str]:
    """Auth headers for this e2e script's own WebSocket handshake (#14989).

    api.terminal.terminal_websocket now authenticates every handshake
    (#14960) via the internal-service key from its one reader,
    node_proxy.internal_api_key() (#17856 row 13a) -- the
    same credential auth_middleware.verify_internal_api_key checks -- rather
    than a bare value or a parallel path. Empty when unconfigured, matching
    verify_internal_api_key's own "never matches" behaviour for a missing key.
    """
    key = node_proxy.internal_api_key()
    return {"X-Internal-API-Key": key} if key else {}


async def _create_session_via_rest() -> str:
    """Create a real, owned terminal session via the REST endpoint (#14989).

    Issue #14961: an unknown session_id is rejected outright, so the id must come from create_terminal_session.
    """
    async with aiohttp.ClientSession(headers=_internal_api_key_headers()) as session:
        async with session.post(
            live_backend_url() + "/api/terminal/sessions",
            json={"user_id": "e2e-test", "security_level": "standard"},
        ) as response:
            assert response.status == 200, f"creating a terminal session answered {response.status}"
            data = await response.json()
    assert data.get("session_id"), f"the new terminal session carries no id: {data}"
    return data["session_id"]


async def _delete_session_via_rest(session_id: str) -> None:
    """Tear the session down so its PTY and threads do not outlive the test (#16828)."""
    async with aiohttp.ClientSession(headers=_internal_api_key_headers()) as session:
        async with session.delete(live_backend_url() + f"/api/terminal/sessions/{session_id}") as response:
            assert response.status == 200, f"deleting terminal session {session_id} answered {response.status}"


async def _drain_until_prompt(websocket) -> None:
    """Read the connection message and the initial prompt."""
    for _ in range(PROMPT_MESSAGES):
        data = json.loads(await asyncio.wait_for(websocket.recv(), timeout=PROMPT_TIMEOUT_SECONDS))
        if data.get("type") == "output" and "$" in data.get("content", ""):
            return
    raise AssertionError("the terminal sent no prompt")


async def _run_command(websocket, command: str) -> str:
    """Send one command and return the output collected until the next prompt or the deadline."""
    await websocket.send(json.dumps({"type": "input", "text": command}))
    collected = ""
    deadline = time.time() + COMMAND_SECONDS
    while time.time() < deadline:
        try:
            data = json.loads(await asyncio.wait_for(websocket.recv(), timeout=READ_TIMEOUT_SECONDS))
        except asyncio.TimeoutError:
            break
        assert data.get("type") != "error", f"the terminal reported an error for {command!r}: {data.get('message')}"
        if data.get("type") == "output":
            content = data.get("content", "")
            collected += content
            if "$" in content and not content.strip().endswith("$"):
                break
    return collected


async def test_simple_terminal():
    """Commands sent over the terminal WebSocket execute and return their own output."""
    session_id = await _create_session_via_rest()
    base = live_backend_url().replace("https://", "wss://").replace("http://", "ws://")
    try:
        async with websockets.connect(
            f"{base}/api/terminal/ws/{session_id}", additional_headers=_internal_api_key_headers()
        ) as websocket:
            await _drain_until_prompt(websocket)
            assert getpass.getuser() in await _run_command(websocket, "whoami")
            assert "/" in await _run_command(websocket, "pwd")
            assert "Simple terminal test" in await _run_command(websocket, "echo 'Simple terminal test'")
            listing = await _run_command(websocket, "ls -la")
            assert "total" in listing or "drwx" in listing
            assert "/tmp" in await _run_command(websocket, "cd /tmp && pwd")  # nosec B108
    finally:
        await _delete_session_via_rest(session_id)


async def test_sessions_api():
    """GET /api/terminal/sessions answers 200 with a JSON body."""
    timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_SECONDS)
    async with aiohttp.ClientSession(headers=_internal_api_key_headers(), timeout=timeout) as session:
        async with session.get(live_backend_url() + "/api/terminal/sessions") as response:
            assert response.status == 200, f"the sessions API answered {response.status}"
            sessions = await response.json()
    assert isinstance(sessions, (dict, list)), f"the sessions API returned {type(sessions).__name__}"
