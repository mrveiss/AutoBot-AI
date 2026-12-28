# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A chat's write to its own workspace, from the dispatcher to the handler, on both paths (#22474).

The workspaces folder is outside the temporary folder, so only the chat's claim allows the write. The chat history,
the account, the role and the records are stand-ins; the dispatcher, the ownership check, the tokens and the handler
are real. Run tokens are enforced in the worker.
"""

from __future__ import annotations

import importlib
import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI

from autobot_shared.auth.mcp_tool_permissions import required_permission
from services.agent_terminal import bridge_workspace, session_workspace
from services.mcp_bridge_workers import worker_entrypoint
from services.mcp_dispatch import MCPDispatcher
from services.mcp_isolated_runtime import IsolatedBridgeClient
from services.mcp_isolation_config import policy_for
from testkit.agent_terminal_workspace import ALICE, COMPANY, Chats, config_for
from tests.conftest import load_real_auth_middleware
from utils.workspaces_root import session_workspace_path, workspace_owner

filesystem = importlib.import_module("api.filesystem_mcp")

CHAT_USER = "11111111-1111-1111-1111-111111111111"
PATH = "/api/filesystem/mcp/write_file"


@pytest.fixture
def own(tmp_path, monkeypatch) -> Path:
    """Chat a's workspace folder, which does not exist yet."""
    root = tmp_path.resolve()
    workspaces = root / "workspaces"
    monkeypatch.setenv("RUN_JWT_SECRET", "a-run-token-secret-of-thirty-two-characters")  # pragma: allowlist secret
    monkeypatch.setattr(session_workspace, "config", config_for(workspaces))
    monkeypatch.setattr("api.filesystem_mcp_io.config", config_for(workspaces))
    monkeypatch.setattr("api.filesystem_mcp_io.TEMP_WRITE_DIR", str(root / "temp"))
    monkeypatch.setattr(filesystem, "ALLOWED_DIRECTORIES", [f"{root / 'temp'}/"])
    return Path(session_workspace_path(workspaces, UUID(COMPANY), workspace_owner("chat-a")))


class _Response:
    def __init__(self, reply: httpx.Response) -> None:
        self.status, self._reply = reply.status_code, reply

    async def json(self):
        return self._reply.json()

    async def text(self):
        return self._reply.text

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False


class _Poster:
    """The shared HTTP client, pointed at the app in-process."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client

    async def post(self, url, json=None, headers=None, **_kwargs):
        return _Response(await self.client.post(httpx.URL(url).path, json=json, headers=headers))


def _worker() -> IsolatedBridgeClient:
    """The real client, its pipe replaced by the worker's own request handler."""
    client = IsolatedBridgeClient("filesystem_mcp", policy_for("filesystem_mcp"))

    async def _pipe(request: dict, timeout: float) -> dict:
        sent = json.loads(json.dumps({"id": 1, **request}))
        return json.loads(json.dumps(await worker_entrypoint._handle_request(filesystem, sent)))

    client._ensure_alive = AsyncMock()
    client._raw_request = _pipe
    return client


@contextmanager
def _stands_in(worker: IsolatedBridgeClient | None):
    registry = MagicMock(get_or_create=AsyncMock(return_value=worker))
    chats = bridge_workspace.ResourceFactory
    with (
        patch("services.mcp_isolated_runtime.get_isolated_registry", return_value=registry),
        patch("auth_middleware.get_auth_middleware", return_value=SimpleNamespace(enable_auth=True), create=True),
        patch("services.mcp_admin_access.current_role_of", AsyncMock(return_value="admin")),
        patch("services.mcp_admin_access.record_committed", AsyncMock(return_value=True)),
        patch("services.run_jwt._is_denied", AsyncMock(return_value=False)),
        patch.object(chats, "get_initialized_chat_history_manager", return_value=Chats(COMPANY)),
        patch.object(bridge_workspace, "_account_name", AsyncMock(return_value=ALICE)),
        patch.object(worker_entrypoint, "_JWT_ENFORCE", True),
    ):
        yield


def _content(path: Path) -> str:
    return path.read_text(encoding="utf-8")


async def _write(path: Path) -> dict:
    dispatcher = MCPDispatcher()
    dispatcher._ensure_cache_fresh = AsyncMock()
    permission = required_permission("write_file").value
    tool = {"bridge": "filesystem_mcp", "endpoint": PATH, "required_permission": permission}
    dispatcher._tool_cache = {"write_file": tool}
    arguments = {"path": str(path), "content": "mine"}
    return await dispatcher.dispatch("write_file", arguments, role="admin", user_id=CHAT_USER, session_id="chat-a")


@pytest.mark.asyncio
async def test_a_worker_writes_in_the_chats_folder_with_run_tokens_enforced(own) -> None:
    with _stands_in(_worker()):
        result = await _write(own / "new.txt")

    assert result["success"], result
    assert _content(own / "new.txt") == "mine"


@pytest.mark.asyncio
async def test_the_in_process_route_writes_in_the_chats_folder(own, monkeypatch) -> None:
    real = load_real_auth_middleware()  # under pytest ``auth_middleware`` is a stub that admits everyone
    monkeypatch.setattr(real, "get_auth_middleware", lambda: SimpleNamespace(get_user_from_request=lambda _r: None))
    app = FastAPI()
    app.include_router(filesystem.router, prefix="/api/filesystem")
    app.dependency_overrides[filesystem.check_admin_permission] = real.check_admin_permission
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        with _stands_in(None), patch("services.mcp_dispatch.get_http_client", return_value=_Poster(client)):
            result = await _write(own / "new.txt")

    assert result["success"], result
    assert _content(own / "new.txt") == "mine"
