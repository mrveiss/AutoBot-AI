# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A REAL filesystem worker process answers each call with that call's own reply (#22474).

Nothing about the pipe is faked. The worker gets a temporary root, and a ``sitecustomize`` of its own that
prints and logs while a file is being read, which is what used to get into the protocol.
"""

from __future__ import annotations

import asyncio
import os
from uuid import UUID

import pytest

from services.mcp_isolated_runtime import IsolatedBridgeClient
from services.mcp_isolation_config import policy_for
from testkit.agent_terminal_workspace import COMPANY
from utils.workspaces_root import session_workspace_path, workspace_owner

_NOISE = """
import aiofiles

_open = aiofiles.open


def _noisy(*args, **kwargs):
    from autobot_shared.logging_manager import get_logger

    print("stray print during a call", flush=True)
    get_logger("noisy").info("log line during a call")
    return _open(*args, **kwargs)


aiofiles.open = _noisy
"""
_CALL_TIMEOUT_S = 90  # the first call includes the worker's imports
_CALLER = {"role": "admin"}
_BIG = 200 * 1024


def _client(tmp_path) -> IsolatedBridgeClient:
    """A client whose worker's allowed root is *tmp_path*."""
    noise = tmp_path / "noise"
    noise.mkdir()
    (noise / "sitecustomize.py").write_text(_NOISE, encoding="utf-8")
    client = IsolatedBridgeClient("filesystem_mcp", policy_for("filesystem_mcp"))
    build = client._build_worker_env

    def _env() -> dict:
        env = build()
        env["AUTOBOT_BASE_DIR"] = str(tmp_path)
        env["AUTOBOT_WORKSPACES_DIR"] = str(tmp_path / "workspaces")  # where the worker may write
        env["PYTHONPATH"] = os.pathsep.join([str(noise), env["PYTHONPATH"]])
        return env

    client._build_worker_env = _env
    return client


async def _read(client: IsolatedBridgeClient, path) -> str:
    arguments = {"path": str(path)}
    result = await client.call_tool("read_text_file", arguments, timeout=_CALL_TIMEOUT_S, caller=_CALLER)
    assert result["success"], result
    return result["result"]["content"]


@pytest.mark.asyncio
async def test_each_call_to_a_real_worker_gets_its_own_answer(tmp_path) -> None:
    for name, text in (("one.txt", "first"), ("two.txt", "second"), ("big.txt", "x" * _BIG)):
        await asyncio.to_thread((tmp_path / name).write_text, text, "utf-8")
    client = _client(tmp_path)
    try:
        assert await _read(client, tmp_path / "one.txt") == "first"
        worker = client._proc.pid
        assert await _read(client, tmp_path / "two.txt") == "second"
        assert len(await _read(client, tmp_path / "big.txt")) == _BIG
        own = session_workspace_path(tmp_path.resolve() / "workspaces", UUID(COMPANY), workspace_owner("chat-a"))
        claim = {"chat_session_id": "chat-a", "workspace_company": COMPANY}
        written = await client.call_tool(
            "write_file",
            {"path": f"{own}/new.txt", "content": "y" * _BIG},
            timeout=_CALL_TIMEOUT_S,
            workspace_claim=claim,
            caller=_CALLER,
        )
        assert written["success"] and written["result"]["size_bytes"] == _BIG, written
        assert client._proc.pid == worker  # one worker served all of it

        sent = asyncio.Event()
        drain = client._proc.stdin.drain

        async def _drain() -> None:
            await drain()
            sent.set()

        client._proc.stdin.drain = _drain
        cancelled = asyncio.ensure_future(_read(client, tmp_path / "big.txt"))
        await sent.wait()
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        assert await _read(client, tmp_path / "two.txt") == "second"
        assert client._proc.pid != worker
    finally:
        await client.stop()
