# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23347: the namespace check reads every field the delete handler reads (``key`` and ``keys``)."""

import importlib
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from api.redis_mcp.router import RedisToolCallRequest, call_redis_mcp_tool

router_module = importlib.import_module("api.redis_mcp.router")
USER = {"user_id": "u1", "role": "user"}


async def _delete_as_user(args):
    """Delete as a non-admin with the grant check passing, so only the namespace and type checks can refuse."""
    handler = AsyncMock(return_value={"deleted": 1})
    granted = patch.object(router_module, "_has_server_grant", AsyncMock(return_value=True))
    with granted, patch.dict(router_module._TOOL_HANDLERS, {"redis_delete": handler}):
        try:
            await call_redis_mcp_tool(RedisToolCallRequest(tool_name="redis_delete", arguments=args), USER, None)
        except HTTPException as exc:
            return exc.status_code, handler
    return None, handler


@pytest.mark.asyncio
async def test_a_key_in_scope_cannot_smuggle_an_out_of_scope_keys_list():
    status, handler = await _delete_as_user({"key": "autobot:agent:x", "keys": ["session:victim"]})
    assert status == 403
    handler.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("args", [{"keys": "autobot:agent:x"}, {"keys": [1]}, {"key": ["a"]}])
async def test_a_malformed_key_field_is_a_400_and_deletes_nothing(args):
    status, handler = await _delete_as_user(args)
    assert status == 400
    handler.assert_not_awaited()


@pytest.mark.asyncio
async def test_in_scope_keys_still_pass_the_namespace_check():
    status, handler = await _delete_as_user({"keys": ["autobot:agent:a", "autobot:agent:b"]})
    assert status is None
    handler.assert_awaited_once()
