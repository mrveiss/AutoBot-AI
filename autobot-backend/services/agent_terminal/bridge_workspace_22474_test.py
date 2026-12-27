# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which filesystem calls carry a chat's workspace claim, and what carries it (#22474)."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import UUID

import pytest

from services.agent_terminal import bridge_workspace, session_workspace
from services.mcp_bridge_workers import worker_entrypoint
from services.run_jwt import mint_run_jwt, run_jwt_principal, validate_run_jwt
from testkit.agent_terminal_workspace import ALICE, COMPANY, Chats, config_for
from utils.workspaces_root import CHAT_WORKSPACE, session_workspace_path, workspace_owner


@pytest.fixture
def workspaces(tmp_path, monkeypatch):
    monkeypatch.setattr(session_workspace, "config", config_for(tmp_path.resolve() / "ws"))
    monkeypatch.setenv("RUN_JWT_SECRET", "a-run-token-secret-of-thirty-two-characters")  # pragma: allowlist secret
    return tmp_path.resolve() / "ws"


async def _fields(chats, tool: str, account: str = ALICE, session: str | None = "chat-a") -> dict:
    with patch.object(bridge_workspace.ResourceFactory, "get_initialized_chat_history_manager", return_value=chats):
        with patch.object(bridge_workspace, "_account_name", AsyncMock(return_value=account)):
            return await bridge_workspace.workspace_claim_for(tool, "u-1", session)


@pytest.mark.asyncio
@pytest.mark.parametrize(("tool", "made"), [("write_file", True), ("read_text_file", False)])
async def test_the_owner_of_a_company_chat_gets_the_claim(workspaces, tool, made) -> None:
    fields = await _fields(Chats(COMPANY), tool)

    assert fields == {"workspace_company": COMPANY, "chat_session_id": "chat-a"}
    folder = Path(session_workspace_path(workspaces, UUID(COMPANY), workspace_owner("chat-a")))
    assert folder.is_dir() is made
    assert not made or folder.stat().st_mode & 0o777 == 0o700


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("chats", "account", "session"),
    [
        (Chats(COMPANY, owner="bob"), ALICE, "chat-a"),
        (Chats(None), ALICE, "chat-a"),
        (Chats(COMPANY), None, "chat-a"),
        (Chats(COMPANY), ALICE, None),
        (None, ALICE, "chat-a"),
    ],
)
async def test_every_doubt_leaves_the_call_without_a_claim(workspaces, chats, account, session) -> None:
    assert await _fields(chats, "write_file", account, session) == {}
    assert not workspaces.exists()


def test_a_participant_who_is_an_administrator_gets_no_claim(workspaces) -> None:
    """Sharing a chat does not share its workspace, whatever role the participant has."""
    shared = AsyncMock(return_value=True)
    with patch("security.session_shares.durable_is_participant", shared):
        assert asyncio.run(_fields(Chats(COMPANY, owner="bob"), "write_file")) == {}
    assert not workspaces.exists()


@pytest.mark.asyncio
async def test_a_worker_binds_each_calls_own_claim_and_nothing_from_its_arguments(workspaces) -> None:
    seen = []
    claim = {"workspace_company": COMPANY, "chat_session_id": "chat-a"}

    async def _tool(*_args) -> dict:
        seen.append(CHAT_WORKSPACE.get())
        return {}

    with patch.object(worker_entrypoint, "_invoke_tool", _tool), patch.object(worker_entrypoint, "_JWT_ENFORCE", False):
        for params in ({"workspace_claim": claim}, {"arguments": {"workspace_claim": claim}}):
            await worker_entrypoint._handle_request(None, {"id": 1, "method": "call", "params": params})

    assert seen == [(COMPANY, "chat-a"), None]


@pytest.mark.asyncio
async def test_a_claim_is_signed_only_with_a_user_and_a_chat(workspaces) -> None:
    both = {"user_id": "u-1", "chat_session_id": "chat-a"}
    for extra, carried in ((both, COMPANY), ({"user_id": "u-1"}, None), ({"chat_session_id": "chat-a"}, None)):
        token = mint_run_jwt("run", "task", "agent", "default", [], workspace_company=COMPANY, **extra)
        with patch("services.run_jwt._is_denied", AsyncMock(return_value=False)):
            principal = run_jwt_principal(await validate_run_jwt(token))
        assert principal.get("workspace_company") == carried
