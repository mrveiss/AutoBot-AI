# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A run JWT gets the user limits on the raw Redis tools, whatever its user's role (#18122)."""

from __future__ import annotations

import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from api.redis_mcp.rbac import RESTRICTED_DATABASES
from api.redis_mcp.router import (
    RedisToolCallRequest,
    call_redis_mcp_tool,
    get_redis_mcp_tools,
    redis_mcp_tool_endpoint,
)
from autobot_shared.redis_management.types import DATABASE_MAPPING
from services import mcp_approval_grant_23347_test as grant_tests
from services.mcp_approval_grant import mint_grant
from services.run_jwt import run_jwt_principal

# The package re-exports `router` (an APIRouter), so `from api.redis_mcp import router` is not the module.
router_module = importlib.import_module("api.redis_mcp.router")

MODEL = run_jwt_principal({"run_id": "r1", "user_id": "a1", "user_role": "admin"})
ADMIN = {"user_id": "a1", "role": "admin", "auth_method": "jwt"}
ledger = grant_tests.ledger  # autouse fixture, bound by assignment: the single-use store for grants
OUTSIDE = "app:note"
INSIDE = "autobot:agent:note"
RESTRICTED_NAMES = sorted(
    name for name, number in DATABASE_MAPPING.items() if number in {DATABASE_MAPPING[n] for n in RESTRICTED_DATABASES}
)
REFUSED = [
    ("redis_get", {"key": OUTSIDE}),
    ("redis_get", {"key": OUTSIDE, "database": "main"}),
    ("redis_scan_keys", {}),
    ("redis_scan_keys", {"pattern": "*"}),
    ("redis_xrange", {"key": OUTSIDE}),
    ("redis_stream_health", {"key": OUTSIDE}),
    ("redis_vector_search", {"index_name": "idx:other", "query_text": "q"}),
    ("redis_vector_index_info", {"index_name": "idx:other"}),
    ("redis_set", {"key": OUTSIDE, "value": "v"}),
    ("redis_slowlog", {}),
    ("redis_client_list", {}),
    *[("redis_get", {"key": INSIDE, "database": name}) for name in RESTRICTED_NAMES],
    ("redis_set", {"key": INSIDE, "value": "v", "database": "sessions"}),
    ("redis_dbsize", {"database": "knowledge"}),
]


async def _call(user: dict, tool: str, args: dict, via: str = "call") -> AsyncMock:
    handler = AsyncMock(return_value={"ok": True})
    request = RedisToolCallRequest(tool_name=tool, arguments=args)
    with (
        patch.dict(router_module._TOOL_HANDLERS, {tool: handler}),
        patch("knowledge.root_read.audit_admin_read", AsyncMock(return_value=True)),
    ):
        if via == "call":
            await call_redis_mcp_tool(request, user)
        else:
            await redis_mcp_tool_endpoint(tool, request, user)
    return handler


@pytest.mark.asyncio
@pytest.mark.parametrize("via", ["call", "per-tool"])
@pytest.mark.parametrize(("tool", "args"), REFUSED)
async def test_an_admins_run_is_refused_outside_the_agent_scope(tool: str, args: dict, via: str) -> None:
    with pytest.raises(HTTPException) as refused:
        await _call(MODEL, tool, args, via)

    assert refused.value.status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize(("tool", "args"), REFUSED)
async def test_the_same_admin_signed_in_directly_is_unchanged(tool: str, args: dict) -> None:
    (await _call(ADMIN, tool, args)).assert_awaited_once_with(args)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("redis_get", {"key": INSIDE}),
        ("redis_scan_keys", {"pattern": INSIDE + "*"}),
        ("redis_set", {"key": INSIDE, "value": "v"}),
        ("redis_vector_search", {"query_text": "q"}),
    ],
)
async def test_the_agent_namespace_still_works_for_a_run(tool: str, args: dict) -> None:
    (await _call(MODEL, tool, args)).assert_awaited_once_with(args)


@pytest.mark.asyncio
async def test_the_listing_hides_admin_tools_from_a_run() -> None:
    model = {tool["name"] for tool in await get_redis_mcp_tools(MODEL)}
    admin = {tool["name"] for tool in await get_redis_mcp_tools(ADMIN)}

    assert admin - model == {"redis_client_list", "redis_slowlog"}


@pytest.mark.asyncio
@pytest.mark.parametrize("sign_in", [True, False], ids=["sign-in-on", "sign-in-off"])
async def test_the_registrys_key_lists_the_admin_tools_only_while_sign_in_is_off(sign_in: bool) -> None:
    key = {"username": "service:mcp-tool-registry", "role": "service", "service": True}
    with patch.object(router_module, "get_auth_middleware", return_value=SimpleNamespace(enable_auth=sign_in)):
        listed = {tool["name"] for tool in await get_redis_mcp_tools(key)}

    admin_only = {"redis_client_list", "redis_slowlog"}
    assert listed & admin_only == (set() if sign_in else admin_only)


PLAIN_RUN = run_jwt_principal({"run_id": "r2", "user_id": "u1", "user_role": "user"})
DELETE = {"keys": [OUTSIDE]}


def _approved(user: dict, args: dict, tool: str = "redis_delete"):
    """The request the dispatcher sends once a person approved exactly this call."""
    return grant_tests._http(mint_grant(tool, args, user_id=user["user_id"], session_id=grant_tests.SESSION))


async def _send(user: dict, args: dict, http_request, tool: str = "redis_delete") -> tuple[dict, AsyncMock]:
    handler = AsyncMock(return_value={"deleted": 1})
    with patch.dict(router_module._TOOL_HANDLERS, {tool: handler}):
        request = RedisToolCallRequest(tool_name=tool, arguments=args)
        return await call_redis_mcp_tool(request, user, http_request), handler


@pytest.mark.asyncio
async def test_a_delete_a_person_approved_runs_from_an_admins_chat() -> None:
    _, handler = await _send(MODEL, DELETE, _approved(MODEL, DELETE))

    handler.assert_awaited_once_with(DELETE)


@pytest.mark.asyncio
async def test_without_a_grant_the_admins_run_deletes_nothing() -> None:
    result, handler = await _send(MODEL, DELETE, None)

    assert result["status"] == "approval_required"
    handler.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_restricted_database_is_refused_and_the_grant_stays_unspent(ledger) -> None:
    args = {**DELETE, "database": "knowledge"}
    approved = _approved(MODEL, args)
    with pytest.raises(HTTPException) as refused:
        await _send(MODEL, args, approved)

    assert refused.value.status_code == 403
    assert await grant_tests.redeem_grant(
        approved.headers[grant_tests.GRANT_HEADER], "redis_delete", args, "a1", grant_tests.SESSION
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "user",
    [PLAIN_RUN, {"user_id": "a1", "role": "admin"}, {"user_id": "a1", "role": "admin", "auth_method": "device_jwt"}],
    ids=["non-admin run", "no auth method", "device token"],
)
async def test_a_grant_does_not_widen_any_other_caller(user: dict) -> None:
    with pytest.raises(HTTPException) as refused:
        await _send(user, DELETE, _approved(user, DELETE))

    assert refused.value.status_code == 403


@pytest.mark.asyncio
async def test_no_other_write_tool_gets_the_exception() -> None:
    args = {"key": OUTSIDE, "value": "v"}
    with pytest.raises(HTTPException) as refused:
        await _send(MODEL, args, _approved(MODEL, args, "redis_set"), "redis_set")

    assert refused.value.status_code == 403
