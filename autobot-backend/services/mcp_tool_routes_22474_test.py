# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every registered MCP tool has its route, and only the listings open to the service key (#22474)."""

from __future__ import annotations

import importlib
import inspect
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.routing import APIRoute

from api.mcp_registry import _BRIDGE_MODULE_REGISTRY, list_all_mcp_tools
from auth_service_opt_in import SERVICE_OPT_IN_ATTR
from services.mcp_dispatch import MCPDispatcher
from services.mcp_tool_routes import ADMIN_GATED_BRIDGES, GET_TOOLS, tool_endpoint
from services.run_jwt_bridge_routes import RUN_JWT_BRIDGE_ROUTES

_BRIDGES = [pytest.param(module, name, listing, id=name) for module, name, listing, _ in _BRIDGE_MODULE_REGISTRY]
#: Held back from a run token: its tools run SQL on stored data (the raw data rule, #22474).
_CLOSED_TO_CHAT = frozenset({"database_mcp"})


def _routes(module_path: str) -> list[APIRoute]:
    return [r for r in importlib.import_module(module_path).router.routes if isinstance(r, APIRoute)]


def _listing_route(module_path: str) -> APIRoute:
    [route] = [r for r in _routes(module_path) if r.path.endswith("/mcp/tools") and "GET" in r.methods]
    return route


async def _tool_names(module_path: str) -> list[str]:
    handler = _listing_route(module_path).endpoint
    admin = {"role": "admin", "auth_method": "jwt"}
    listed = await handler(
        **({"current_user": admin} if "current_user" in inspect.signature(handler).parameters else {})
    )
    listed = listed["tools"] if isinstance(listed, dict) else listed
    return [tool["name"] if isinstance(tool, dict) else tool.name for tool in listed]


@pytest.mark.asyncio
@pytest.mark.parametrize(("module_path", "bridge", "listing"), _BRIDGES)
async def test_every_registered_tool_has_a_matching_route(module_path: str, bridge: str, listing: str) -> None:
    served = {(r.path.partition("/mcp/")[2], method) for r in _routes(module_path) for method in r.methods}
    names = await _tool_names(module_path)

    missing = [
        name
        for name in names
        for method in ["GET" if name in GET_TOOLS else "POST"]
        if (tool_endpoint(listing, name).partition("/mcp/")[2], method) not in served
        and ("{tool_name}", method) not in served
    ]
    assert names and not missing


@pytest.mark.parametrize(("module_path", "bridge", "listing"), _BRIDGES)
def test_the_admin_gated_set_is_the_bridges_that_require_an_administrator(
    module_path: str, bridge: str, listing: str
) -> None:
    source = inspect.getsource(importlib.import_module(module_path))
    assert ("Depends(check_admin" in source) == (bridge in ADMIN_GATED_BRIDGES)


@pytest.mark.asyncio
@pytest.mark.parametrize(("module_path", "bridge", "listing"), _BRIDGES)
async def test_a_run_token_reaches_the_admin_tools_except_the_raw_database_ones(
    module_path: str, bridge: str, listing: str
) -> None:
    if bridge not in ADMIN_GATED_BRIDGES:
        pytest.skip("not an admin-only bridge")
    listed = [tool_endpoint(listing, name) in RUN_JWT_BRIDGE_ROUTES for name in await _tool_names(module_path)]

    assert not any(listed) if bridge in _CLOSED_TO_CHAT else all(listed)


@pytest.mark.parametrize(("module_path", "bridge", "listing"), _BRIDGES)
def test_only_the_tool_listing_is_open_to_the_service_key(module_path: str, bridge: str, listing: str) -> None:
    opted_in = [r.path for r in _routes(module_path) if getattr(r.endpoint, SERVICE_OPT_IN_ATTR, None)]

    assert opted_in == [_listing_route(module_path).path]


@pytest.mark.asyncio
async def test_the_dispatcher_reads_the_registry_with_the_service_key() -> None:
    client = MagicMock()
    client.get.side_effect = RuntimeError("stop after the request is built")
    key = {"X-Internal-API-Key": "k"}
    with (
        patch("services.mcp_dispatch.get_http_client", return_value=client),
        patch("services.mcp_dispatch.key_headers_for", AsyncMock(return_value=key)),
    ):
        await MCPDispatcher().refresh_tool_cache()

    assert client.get.call_args.kwargs["headers"] == key
    assert getattr(list_all_mcp_tools, SERVICE_OPT_IN_ATTR, None)
