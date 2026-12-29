# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An administrator's chat on an admin-only MCP tool: current role, record, and the refused cases (#22474)."""

from __future__ import annotations

import importlib
from contextlib import contextmanager
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi import FastAPI

from async_chat_workflow import WorkflowMessage
from autobot_shared.auth.mcp_tool_permissions import required_permission
from chat_workflow.tool_permission_gate import note_refused
from services.mcp_admin_access import bridge_refusal
from services.mcp_dispatch import MCPDispatcher
from services.mcp_tool_routes import run_agent_id, run_task_id
from services.run_jwt import mint_run_jwt
from tests.conftest import load_real_auth_middleware

thinking = importlib.import_module("api.sequential_thinking_mcp")
redis_router = importlib.import_module("api.redis_mcp.router")

PATH = "/api/sequential_thinking/mcp/sequential_thinking"
CHAT_USER = "11111111-1111-1111-1111-111111111111"
THOUGHT = {
    "thought": "a-thought-not-to-be-recorded",
    "thought_number": 1,
    "total_thoughts": 1,
    "next_thought_needed": False,
}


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


@pytest.fixture
def app(monkeypatch) -> FastAPI:
    """The bridge behind the real admin gate; only the credential and account stores are stubbed."""
    real = load_real_auth_middleware()  # under pytest ``auth_middleware`` is a stub that admits everyone
    monkeypatch.setenv("RUN_JWT_SECRET", "x" * 48)
    monkeypatch.setattr(real, "get_auth_middleware", lambda: SimpleNamespace(get_user_from_request=lambda _r: None))
    built = FastAPI()
    built.include_router(thinking.router, prefix="/api/sequential_thinking")
    built.dependency_overrides[thinking.check_admin_permission] = real.check_admin_permission
    return built


@pytest.fixture
def redis_app(monkeypatch):
    """The Redis bridge behind the real ``get_current_user``; only the credential stores are stubbed."""
    real = load_real_auth_middleware()
    monkeypatch.setenv("RUN_JWT_SECRET", "x" * 48)
    middleware = SimpleNamespace(
        get_user_from_request=lambda _request: None,
        _extract_user_from_run_jwt=partial(real.AuthenticationMiddleware._extract_user_from_run_jwt, None),
        _extract_user_from_device_jwt=AsyncMock(return_value=None),
    )
    monkeypatch.setattr(real, "get_auth_middleware", lambda: middleware)
    built = FastAPI()
    built.include_router(redis_router.router, prefix="/api/redis")
    built.dependency_overrides[redis_router.get_current_user] = real.get_current_user
    with patch("services.run_jwt._is_denied", AsyncMock(return_value=False)), patch("services.run_jwt.audit_record"):
        yield built


@contextmanager
def _account(role: str | None):
    """The account holds *role* now; records and the run-token denylist are stubbed."""
    with (
        patch("services.mcp_admin_access.current_role_of", AsyncMock(return_value=role)),
        patch("services.mcp_admin_access.record_committed", AsyncMock(return_value=True)) as recorded,
        patch("services.run_jwt._is_denied", AsyncMock(return_value=False)),
        patch("auth_rbac.audit_role_denied"),
    ):
        yield recorded


def _token(role: str = "admin", tool: str = "sequential_thinking", bridge: str = "sequential_thinking_mcp") -> str:
    scope = ["task:read"]
    return mint_run_jwt(
        "r1", run_task_id(tool), run_agent_id(bridge), "default", scope, user_id=CHAT_USER, user_role=role
    )


async def _post(app: FastAPI, token: str) -> int:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        reply = await client.post(PATH, json=THOUGHT, headers={"Authorization": f"Bearer {token}"})
    return reply.status_code


async def _dispatch(app: FastAPI, turn_role: str, user_id: str | None = CHAT_USER, args: dict = THOUGHT) -> dict:
    dispatcher = MCPDispatcher()
    dispatcher._ensure_cache_fresh = AsyncMock()
    dispatcher._tool_cache = {
        "sequential_thinking": {
            "bridge": "sequential_thinking_mcp",
            "endpoint": PATH,
            "required_permission": required_permission("sequential_thinking").value,
        }
    }
    isolated = MagicMock(get_or_create=AsyncMock(return_value=None))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        with (
            patch("services.mcp_dispatch.get_http_client", return_value=_Poster(client)),
            patch("services.mcp_isolated_runtime.get_isolated_registry", return_value=isolated),
            patch("auth_middleware.get_auth_middleware", return_value=SimpleNamespace(enable_auth=True), create=True),
        ):
            return await dispatcher.dispatch(
                "sequential_thinking", args, role=turn_role, user_id=user_id, session_id="chat-1"
            )


def _outcomes(recorded: AsyncMock) -> list[str]:
    return [call.args[0].outcome for call in recorded.await_args_list]


@pytest.mark.asyncio
async def test_an_administrators_chat_reaches_the_route_through_the_dispatcher(app) -> None:
    with _account("admin") as gate_record:
        result = await _dispatch(app, "admin")

    assert result["success"], result
    assert _outcomes(gate_record) == ["admitted", "admitted", "success"]  # dispatcher, route gate, dispatcher
    for call in gate_record.await_args_list:
        event = call.args[0]
        assert (event.actor_id, event.resource_id, event.session_id) == (CHAT_USER, "sequential_thinking", "chat-1")
        assert THOUGHT["thought"] not in str(event.metadata)  # no argument values


@pytest.mark.asyncio
async def test_a_route_that_refuses_the_arguments_names_the_fields_and_no_value(app) -> None:
    with _account("admin"):
        result = await _dispatch(app, "admin", args={"thought_number": "not-a-number", "total_thoughts": 1})

    told = "invalid arguments for sequential_thinking: next_thought_needed, thought, thought_number"
    assert not result["success"]
    assert result["result"] == f"Bridge sequential_thinking_mcp returned 422: {told}"


@pytest.mark.parametrize("body", ["", "no json", "[]", '{"detail": "text"}', '{"detail": []}', '{"detail": [{}]}'])
def test_a_refusal_whose_body_names_no_field_gives_the_status_alone(body: str) -> None:
    assert bridge_refusal("git_mcp", "git_log", 422, body)["result"] == "Bridge git_mcp returned 422"


@pytest.mark.asyncio
@pytest.mark.parametrize("held_now", ["user", None], ids=["demoted", "disabled"])
async def test_the_role_held_now_decides_not_the_one_in_the_turn(app, held_now) -> None:
    with _account(held_now) as recorded:
        result = await _dispatch(app, "admin")

    assert not result["success"]
    assert _outcomes(recorded) == ["denied"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("turn_role", "held_now", "user_id"),
    [("admin", "admin", None), ("user", "admin", CHAT_USER), ("admin", "user", CHAT_USER)],
    ids=["no-verified-user", "resumed-as-the-approver-not-the-turn", "approver-is-admin-owner-is-not"],
)
async def test_both_the_turn_and_the_verified_user_must_be_an_administrator(app, turn_role, held_now, user_id) -> None:
    with _account(held_now) as recorded:
        result = await _dispatch(app, turn_role, user_id)

    assert not result["success"]
    assert _outcomes(recorded) == ["denied"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "bridge"),
    [("generate_summary", "structured_thinking_mcp"), ("sequential_thinking", "git_mcp")],
)
async def test_a_token_minted_for_another_tool_is_refused(app, tool: str, bridge: str) -> None:
    with _account("admin"):
        assert await _post(app, _token(tool=tool, bridge=bridge)) == 401


@pytest.mark.asyncio
@pytest.mark.parametrize(("held_now", "status"), [("admin", 200), ("user", 403), (None, 401)])
async def test_the_route_reads_the_role_from_the_account_not_the_token(app, held_now, status: int) -> None:
    with _account(held_now):
        assert await _post(app, _token("admin")) == status


@pytest.mark.asyncio
async def test_a_refusal_at_the_route_is_recorded(app) -> None:
    with _account("user") as gate_record:
        await _post(app, _token("user"))

    assert gate_record.await_args.args[0].outcome == "denied"


@pytest.mark.asyncio
async def test_an_expired_token_is_refused(app) -> None:
    with patch("services.run_jwt._ttl", return_value=-60):
        token = _token("admin")
    with _account("admin"):
        assert await _post(app, token) == 401


@pytest.mark.asyncio
async def test_a_call_that_cannot_be_recorded_does_not_run(app) -> None:
    with _account("admin") as gate_record:
        gate_record.return_value = False
        assert await _post(app, _token("admin")) == 503


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("redis_get", {"key": "app:note"}),
        ("redis_set", {"key": "app:note", "value": "v"}),
        ("redis_get", {"key": "autobot:agent:x", "database": "knowledge"}),
        ("redis_client_list", {}),
        ("redis_slowlog", {}),
    ],
)
async def test_the_raw_data_tools_stay_limited_in_an_administrators_chat(tool: str, args: dict, redis_app) -> None:
    handler = AsyncMock()
    dispatcher = MCPDispatcher()
    dispatcher._ensure_cache_fresh = AsyncMock()
    permission = required_permission(tool).value
    entry = {"bridge": "redis_mcp", "endpoint": f"/api/redis/mcp/{tool}", "required_permission": permission}
    dispatcher._tool_cache = {tool: entry}
    transport = httpx.ASGITransport(app=redis_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        with (
            patch("services.mcp_dispatch.get_http_client", return_value=_Poster(client)),
            patch(
                "services.mcp_isolated_runtime.get_isolated_registry",
                return_value=MagicMock(get_or_create=AsyncMock(return_value=None)),
            ),
            patch.dict(redis_router._TOOL_HANDLERS, {tool: handler}),
        ):
            result = await dispatcher.dispatch(tool, args, role="admin", user_id=CHAT_USER, session_id="chat-1")

    assert not result["success"] and result["result"] == "Bridge redis_mcp returned 403", result
    handler.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_ordinary_users_refusal_before_dispatch_is_recorded() -> None:
    refusal = WorkflowMessage(type="error", content="cancelled", metadata={"reason": "permission_denied"})
    tool = {"name": "sequential_thinking", "bridge": "sequential_thinking_mcp"}
    ctx = SimpleNamespace(context={"verified_user_id": CHAT_USER})
    with patch("chat_workflow.tool_permission_gate.record_admin_tool", AsyncMock()) as recorded:
        assert await note_refused(refusal, tool, ctx, "chat-1") is refusal

    assert recorded.await_args.args == (CHAT_USER, "sequential_thinking", "sequential_thinking_mcp", "denied")
