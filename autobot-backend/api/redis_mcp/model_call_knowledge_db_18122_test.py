# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A run JWT has none of its user's admin reach through raw Redis tools (#18122)."""

from __future__ import annotations

import importlib
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from api.redis_mcp.rbac import RESTRICTED_DATABASES, model_call_refusal
from api.redis_mcp.router import RedisToolCallRequest, call_redis_mcp_tool, redis_mcp_tool_endpoint
from autobot_shared.redis_management.types import DATABASE_MAPPING
from services.run_jwt import run_jwt_principal

# The package re-exports `router` (an APIRouter), so `from api.redis_mcp import router` is not the module.
router_module = importlib.import_module("api.redis_mcp.router")

MODEL = run_jwt_principal({"run_id": "r1", "user_id": "a1", "user_role": "admin"})
ADMIN = {"user_id": "a1", "role": "admin", "auth_method": "jwt"}
READ = {"key": "fact:abc", "database": "knowledge"}


@pytest.mark.asyncio
@pytest.mark.parametrize("via", ["call", "per-tool"])
async def test_a_model_call_is_refused_the_knowledge_database(via: str) -> None:
    handler = AsyncMock()
    request = RedisToolCallRequest(tool_name="redis_hgetall", arguments=READ)
    with patch.dict(router_module._TOOL_HANDLERS, {"redis_hgetall": handler}):
        with pytest.raises(HTTPException) as refused:
            if via == "call":
                await call_redis_mcp_tool(request, MODEL)
            else:
                await redis_mcp_tool_endpoint("redis_hgetall", request, MODEL)

    assert refused.value.status_code == 403 and "from chat" in refused.value.detail
    handler.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("user", "args"), [(ADMIN, READ), (MODEL, {"key": "autobot:agent:n"})], ids=["admin", "model"])
async def test_the_direct_admin_and_the_models_other_reads_still_run(user: dict, args: dict) -> None:
    handler = AsyncMock(return_value={"ok": True})
    with (
        patch.dict(router_module._TOOL_HANDLERS, {"redis_hgetall": handler}),
        patch("knowledge.root_read.audit_admin_read", AsyncMock(return_value=True)),
    ):
        await call_redis_mcp_tool(RedisToolCallRequest(tool_name="redis_hgetall", arguments=args), user)

    handler.assert_awaited_once_with(args)


RESTRICTED_NUMBERS = {DATABASE_MAPPING[n] for n in RESTRICTED_DATABASES}


@pytest.mark.parametrize("name", [n for n, number in DATABASE_MAPPING.items() if number in RESTRICTED_NUMBERS])
def test_every_name_of_a_restricted_database_is_refused(name: str) -> None:
    assert model_call_refusal(MODEL, "redis_get", {"database": name})
    assert model_call_refusal(ADMIN, "redis_get", {"database": name}) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("redis_set", {"key": "k", "value": "v", "database": "sessions"}),
        ("redis_hset", {"key": "k", "field": "f", "value": "v", "database": "agents"}),
        ("redis_slowlog", {}),
        ("redis_slowlog", {"database": "main"}),
    ],
)
async def test_a_model_call_neither_writes_there_nor_reads_the_slow_log(tool: str, args: dict) -> None:
    handler = AsyncMock()
    with patch.dict(router_module._TOOL_HANDLERS, {tool: handler}):
        with pytest.raises(HTTPException) as refused:
            await call_redis_mcp_tool(RedisToolCallRequest(tool_name=tool, arguments=args), MODEL)

    assert refused.value.status_code == 403
    handler.assert_not_awaited()


@pytest.mark.parametrize("database", [DATABASE_MAPPING["knowledge"], str(DATABASE_MAPPING["knowledge"]), "", None])
def test_a_number_or_blank_is_not_a_way_in(database) -> None:
    """Neither is a database name: the client lookup the handlers use refuses it, so nothing is read."""
    from autobot_shared.redis_management.database_names import database_number

    assert model_call_refusal(MODEL, "redis_get", {"database": database}) is None
    with pytest.raises((KeyError, TypeError, AttributeError)):
        database_number(database)


def test_a_call_naming_no_database_is_refused_when_the_default_is_a_restricted_one() -> None:
    """An override can put a restricted database on the default number."""
    with patch.dict(DATABASE_MAPPING, {"knowledge": DATABASE_MAPPING["main"]}):
        assert model_call_refusal(MODEL, "redis_get", {})
    assert model_call_refusal(MODEL, "redis_get", {}) is None
