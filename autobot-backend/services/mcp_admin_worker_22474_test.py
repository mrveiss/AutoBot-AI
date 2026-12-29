# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Records around a worker-run admin tool, tools closed to chat, and the account lookup behind them (#22474)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared.auth.mcp_tool_permissions import required_permission
from services import mcp_admin_access
from services.mcp_dispatch import MCPDispatcher
from services.workflow_automation import command_step

CHAT_USER = "11111111-1111-1111-1111-111111111111"


@contextmanager
def _worker(tool: str, bridge: str, *, stored: bool = True, **call_tool):
    """A dispatcher whose *bridge* runs in a worker, for an administrator; yields it, the worker and the records."""
    dispatcher = MCPDispatcher()
    dispatcher._ensure_cache_fresh = AsyncMock()
    permission = required_permission(tool).value
    dispatcher._tool_cache = {tool: {"bridge": bridge, "endpoint": "/unused", "required_permission": permission}}
    worker = MagicMock(call_tool=AsyncMock(**(call_tool or {"return_value": {"success": True}})))
    registry = MagicMock(get_or_create=AsyncMock(return_value=worker))
    auth = SimpleNamespace(enable_auth=True)
    with (
        patch("services.mcp_isolated_runtime.get_isolated_registry", return_value=registry),
        patch("auth_middleware.get_auth_middleware", return_value=auth, create=True),
        patch("services.mcp_admin_access.current_role_of", AsyncMock(return_value="admin")),
        patch("services.mcp_admin_access.record_committed", AsyncMock(return_value=stored)) as recorded,
    ):
        yield dispatcher, worker, recorded


def _outcomes(recorded: AsyncMock) -> list[str]:
    return [call.args[0].outcome for call in recorded.await_args_list]


async def _run(dispatcher: MCPDispatcher, tool: str) -> dict:
    return await dispatcher.dispatch(tool, {}, role="admin", user_id=CHAT_USER, session_id="chat-1")


@pytest.mark.asyncio
async def test_a_worker_run_tool_is_recorded_before_it_runs_and_after() -> None:
    with _worker("read_text_file", "filesystem_mcp") as (dispatcher, worker, recorded):
        seen: list[list[str]] = []
        worker.call_tool.side_effect = lambda *_a, **_k: seen.append(_outcomes(recorded)) or {"success": True}
        await _run(dispatcher, "read_text_file")

    assert seen == [["admitted"]]
    assert _outcomes(recorded) == ["admitted", "success"]


@pytest.mark.asyncio
async def test_a_worker_run_tool_that_cannot_be_recorded_does_not_run() -> None:
    with _worker("read_text_file", "filesystem_mcp", stored=False) as (dispatcher, worker, _):
        result = await _run(dispatcher, "read_text_file")

    assert not result["success"]
    worker.call_tool.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("error", "outcome"), [(RuntimeError, "failure"), (asyncio.CancelledError, "cancelled")])
async def test_the_outcome_is_recorded_when_the_call_raises(error: type[BaseException], outcome: str) -> None:
    with _worker("read_text_file", "filesystem_mcp", side_effect=error()) as (dispatcher, _, recorded):
        with pytest.raises(error):
            await _run(dispatcher, "read_text_file")

    assert _outcomes(recorded) == ["admitted", outcome]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "bridge"),
    [
        ("navigate", "browser_mcp"),
        ("evaluate", "browser_mcp"),
        ("desktop_keyboard_type", "vnc_mcp"),
        ("database_query", "database_mcp"),
    ],
)
async def test_a_tool_closed_to_chat_is_refused_to_an_administrator(tool: str, bridge: str) -> None:
    with _worker(tool, bridge) as (dispatcher, worker, recorded):
        result = await _run(dispatcher, tool)

    assert not result["success"]
    worker.call_tool.assert_not_awaited()
    assert _outcomes(recorded) == ["denied"]


@contextmanager
def _store(**get_user):
    @asynccontextmanager
    async def session():
        yield MagicMock()

    with (
        patch.object(command_step, "db_session_context", session),
        patch.object(command_step.UserService, "get_user", AsyncMock(**get_user)),
        patch.object(command_step.UserService, "account_role", return_value="admin"),
    ):
        yield


def _account(*, active: bool = True, deleted: bool = False) -> SimpleNamespace:
    return SimpleNamespace(is_active=active, deleted_at=datetime.now(tz=timezone.utc) if deleted else None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("user_id", "get_user", "role"),
    [
        (CHAT_USER, {"return_value": _account()}, "admin"),
        (CHAT_USER, {"return_value": _account(active=False)}, None),
        (CHAT_USER, {"return_value": _account(deleted=True)}, None),
        (CHAT_USER, {"return_value": None}, None),
        (CHAT_USER, {"side_effect": ConnectionError()}, None),
        ("config-user", {"return_value": _account()}, None),
    ],
    ids=["active", "disabled", "deleted", "missing", "store-unreachable", "not-an-account-id"],
)
async def test_only_a_usable_account_has_a_current_role(user_id: str, get_user: dict, role: str | None) -> None:
    with _store(**get_user):
        assert await mcp_admin_access.current_role_of(user_id) == role
