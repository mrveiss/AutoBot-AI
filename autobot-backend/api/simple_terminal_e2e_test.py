#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Simplified terminal WebSocket and sessions API against a live backend (#23563).

Every check asserts on what the backend returns. The sessions and their socket need an administrator login (the
internal service key is not a user, #16333), and a run without a working terminal fails here.
"""

import asyncio
import json
import time

import aiohttp
import websockets

from tests.test_helpers import live_auth_headers, live_backend_url

CONNECT_TIMEOUT_SECONDS = 5.0
READ_TIMEOUT_SECONDS = 1.0
COMMAND_SECONDS = 5
REQUEST_TIMEOUT_SECONDS = 5


async def _create_session_via_rest() -> str:
    """Create a real, owned terminal session via the REST endpoint (#14989).

    Issue #14961: an unknown session_id is rejected outright, so the id must come from create_terminal_session.
    """
    async with aiohttp.ClientSession(headers=live_auth_headers()) as session:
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
    async with aiohttp.ClientSession(headers=live_auth_headers()) as session:
        async with session.delete(live_backend_url() + f"/api/terminal/sessions/{session_id}") as response:
            assert response.status == 200, f"deleting terminal session {session_id} answered {response.status}"


async def _run_command(websocket, command: str, expected: str) -> None:
    """Send one command line and read the output until *expected* appears, which the input itself does not hold."""
    await websocket.send(json.dumps({"type": "input", "text": command + "\n"}))
    collected = ""
    deadline = time.time() + COMMAND_SECONDS
    while expected not in collected and time.time() < deadline:
        try:
            data = json.loads(await asyncio.wait_for(websocket.recv(), timeout=READ_TIMEOUT_SECONDS))
        except asyncio.TimeoutError:
            continue
        assert data.get("type") != "error", f"the terminal reported an error for {command!r}: {data.get('content')}"
        if data.get("type") == "output":
            collected += data.get("content", "")
    assert expected in collected, f"{command!r} did not print {expected!r}: {collected!r}"


async def test_simple_terminal():
    """Commands sent over the terminal WebSocket execute and return their own output."""
    headers = live_auth_headers()
    session_id = await _create_session_via_rest()
    base = live_backend_url().replace("https://", "wss://").replace("http://", "ws://")
    try:
        async with websockets.connect(f"{base}/api/terminal/ws/{session_id}", additional_headers=headers) as websocket:
            first = json.loads(await asyncio.wait_for(websocket.recv(), timeout=CONNECT_TIMEOUT_SECONDS))
            assert first.get("type") in ("connected", "output"), f"the terminal did not start: {first}"
            await _run_command(websocket, "echo sum-$((6*7))", "sum-42")
            await _run_command(websocket, "cd /tmp && echo dir=$(pwd)", "dir=/tmp")  # nosec B108
            await _run_command(websocket, "ls -la", "drwx")
    finally:
        await _delete_session_via_rest(session_id)


async def test_sessions_api():
    """GET /api/terminal/sessions answers 200 with a JSON body."""
    timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_SECONDS)
    async with aiohttp.ClientSession(headers=live_auth_headers(), timeout=timeout) as session:
        async with session.get(live_backend_url() + "/api/terminal/sessions") as response:
            assert response.status == 200, f"the sessions API answered {response.status}"
            sessions = await response.json()
    assert isinstance(sessions, (dict, list)), f"the sessions API returned {type(sessions).__name__}"
