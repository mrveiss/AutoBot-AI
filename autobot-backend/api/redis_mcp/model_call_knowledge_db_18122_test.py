# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A run JWT gets the user limits on the raw Redis tools, whatever its user's role (#18122)."""

from __future__ import annotations

import importlib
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
from services.run_jwt import run_jwt_principal

# The package re-exports `router` (an APIRouter), so `from api.redis_mcp import router` is not the module.
router_module = importlib.import_module("api.redis_mcp.router")

MODEL = run_jwt_principal({"run_id": "r1", "user_id": "a1", "user_role": "admin"})
ADMIN = {"user_id": "a1", "role": "admin", "auth_method": "jwt"}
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
