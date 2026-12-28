# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A worker-run filesystem tool through the real client mapping, worker entrypoint and handler (#22474).

Only the subprocess pipe is replaced: the request the client would write is handed to ``_handle_request``. The
handlers run against a temporary root.
"""

from __future__ import annotations

import asyncio
import importlib
import json
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import Depends

from autobot_shared.auth.mcp_tool_permissions import required_permission
from services.mcp_bridge_workers import worker_entrypoint
from services.mcp_dispatch import MCPDispatcher
from services.mcp_isolated_runtime import IsolatedBridgeClient
from services.mcp_isolation_config import policy_for

filesystem = importlib.import_module("api.filesystem_mcp")

CHAT_USER = "11111111-1111-1111-1111-111111111111"


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(filesystem, "ALLOWED_DIRECTORIES", [f"{tmp_path}/"])
    monkeypatch.setattr("api.filesystem_mcp_io.TEMP_WRITE_DIR", str(tmp_path))
    (tmp_path / "note.txt").write_text("hello", encoding="utf-8")
    return tmp_path


def _client() -> IsolatedBridgeClient:
    client = IsolatedBridgeClient("filesystem_mcp", policy_for("filesystem_mcp"))

    async def _pipe(request: dict, timeout: float) -> dict:
        response = await worker_entrypoint._handle_request(filesystem, {"id": 1, **request})
        return json.loads(json.dumps(response))  # what survives the pipe

    client._ensure_alive = AsyncMock()
    client._raw_request = _pipe
    return client


@contextmanager
def _chat(*, held_now: str = "admin"):
    """A dispatcher whose filesystem bridge is the worker above; yields it and the record mock."""
    registry = MagicMock(get_or_create=AsyncMock(return_value=_client()))
    auth = SimpleNamespace(enable_auth=True)
    with (
        patch("services.mcp_isolated_runtime.get_isolated_registry", return_value=registry),
        patch("auth_middleware.get_auth_middleware", return_value=auth, create=True),
        patch("services.mcp_admin_access.current_role_of", AsyncMock(return_value=held_now)),
        patch("services.mcp_admin_access.record_committed", AsyncMock(return_value=True)) as recorded,
    ):
        yield recorded


async def _dispatch(tool: str, arguments: dict) -> dict:
    dispatcher = MCPDispatcher()
    dispatcher._ensure_cache_fresh = AsyncMock()
    permission = required_permission(tool).value
    dispatcher._tool_cache = {
        tool: {"bridge": "filesystem_mcp", "endpoint": "/unused", "required_permission": permission}
    }
    return await dispatcher.dispatch(tool, arguments, role="admin", user_id=CHAT_USER, session_id="chat-1")


def _outcomes(recorded: AsyncMock) -> list[str]:
    return [call.args[0].outcome for call in recorded.await_args_list]


@pytest.mark.asyncio
async def test_an_administrators_chat_reads_and_writes_through_the_worker(root) -> None:
    with _chat() as recorded:
        read = await _dispatch("read_text_file", {"path": str(root / "note.txt")})
        written = await _dispatch("write_file", {"path": str(root / "new.txt"), "content": "x"})

    assert read["success"] and read["result"]["content"] == "hello", read
    saved = await asyncio.to_thread((root / "new.txt").read_text, encoding="utf-8")
    assert written["success"] and saved == "x", written
    assert _outcomes(recorded) == ["admitted", "success", "admitted", "success"]


@pytest.mark.asyncio
async def test_the_get_tool_is_served(root) -> None:
    with _chat():
        result = await _dispatch("list_allowed_directories", {})

    assert result["success"], result
    assert result["result"]["allowed_directories"] == [f"{root}/"]


@pytest.mark.asyncio
async def test_invalid_arguments_are_a_tool_error_naming_fields_only(root) -> None:
    with _chat() as recorded:
        result = await _dispatch("write_file", {"content": {"private": "value"}})

    assert not result["success"]
    assert result["result"] == "invalid arguments for write_file: content, path"
    assert _outcomes(recorded) == ["admitted", "failure"]


@pytest.mark.asyncio
async def test_the_handlers_own_refusal_is_recorded_as_a_failure(root) -> None:
    outside = root.parent / "outside.txt"
    with _chat() as recorded:
        result = await _dispatch("write_file", {"path": str(outside), "content": "x"})

    assert not result["success"] and not outside.exists()
    assert _outcomes(recorded) == ["admitted", "failure"]


@pytest.mark.asyncio
async def test_the_dispatchers_admission_authorises_the_call(root) -> None:
    with _chat(held_now="user") as recorded:
        result = await _dispatch("write_file", {"path": str(root / "new.txt"), "content": "x"})

    assert not result["success"] and not (root / "new.txt").exists()
    assert _outcomes(recorded) == ["denied"]


@pytest.mark.asyncio
async def test_with_run_tokens_enforced_a_request_without_one_does_not_run(root) -> None:
    params = {"tool": "write_file", "arguments": {"path": str(root / "new.txt"), "content": "x"}}
    params["caller"] = {"role": "admin"}
    with (
        patch.object(worker_entrypoint, "_JWT_ENFORCE", True),
        patch.object(worker_entrypoint, "config", SimpleNamespace(mcp_run_jwt="")),
    ):
        response = await worker_entrypoint._handle_request(filesystem, {"id": 1, "method": "call", "params": params})

    assert response["error"]["code"] == -32001 and not (root / "new.txt").exists()


@pytest.mark.asyncio
async def test_a_dependency_other_than_the_admin_gate_is_refused() -> None:
    async def _handler(current_user: dict = Depends(lambda: {})):
        return current_user

    bridge = SimpleNamespace(__name__="b", check_admin_permission=filesystem.check_admin_permission)

    with pytest.raises(RuntimeError):
        worker_entrypoint._endpoint_kwargs(bridge, _handler, "t", {}, "admin")


@pytest.mark.asyncio
async def test_a_role_lost_while_the_call_waited_for_the_worker_stops_it(root) -> None:
    with (
        _chat() as recorded,
        patch("services.mcp_admin_access.current_role_of", AsyncMock(side_effect=["admin", "user"])),
    ):
        result = await _dispatch("write_file", {"path": str(root / "new.txt"), "content": "x"})

    assert not result["success"] and not (root / "new.txt").exists()
    assert _outcomes(recorded) == ["admitted", "denied"]


@pytest.mark.asyncio
async def test_a_token_for_another_tool_is_not_accepted_by_the_worker(root) -> None:
    params = {"tool": "write_file", "arguments": {"path": str(root / "new.txt"), "content": "x"}}
    params["caller"] = {"role": "admin"}
    claims = AsyncMock(return_value={"task_id": "mcp:read_text_file"})
    with patch.object(worker_entrypoint, "_validate_run_jwt_param", claims):
        response = await worker_entrypoint._handle_request(filesystem, {"id": 1, "method": "call", "params": params})

    assert response["error"]["code"] == -32001 and not (root / "new.txt").exists()


@pytest.mark.asyncio
async def test_a_worker_that_does_not_take_the_request_is_stopped_at_the_time_limit() -> None:
    async def _never() -> None:
        await asyncio.Event().wait()

    client = IsolatedBridgeClient("filesystem_mcp", policy_for("filesystem_mcp"))
    proc = SimpleNamespace(stdin=SimpleNamespace(write=lambda _line: None, drain=_never), stdout=MagicMock())
    proc.returncode = 0  # nothing to kill: the stand-in has no process
    client._proc, client._ensure_alive = proc, AsyncMock()

    result = await client.call_tool("read_text_file", {}, timeout=0.05)

    assert result["may_have_run"] is True and client._proc is None and not client._lock.locked()
