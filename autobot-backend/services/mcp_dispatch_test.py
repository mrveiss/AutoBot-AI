# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Tests for MCPDispatcher — dynamic MCP tool discovery and dispatch (#2513).

Coverage:
- Tool cache lookup (empty and populated)
- Dispatch of unknown tool returns error dict
- Dispatch of known tool with successful bridge response
- Dispatch of known tool with failing bridge response
- get_tool_definitions() formats correctly
- refresh_tool_cache() handles registry HTTP errors gracefully
- Cache TTL triggers refresh after expiry (#2598)
- RBAC filtering hides admin-only tools from non-admin callers (#2598, folded
  into the canonical `_would_deny` check at #14523)

#14523: fixture tool dicts now carry `required_permission`, matching what the
real registry (`mcp_registry._build_tool_entry`) always sets. Before this,
`dispatch()` only checked a name-based admin blocklist and everything else was
reachable regardless of declaration; a fixture with no `required_permission`
would now read as "undeclared" and be refused, same as a real one would be.
"""

import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from services.mcp_dispatch import MCPDispatcher, get_mcp_dispatcher
from tests.test_helpers import get_test_backend_url

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_SAMPLE_TOOL = {
    "name": "search_knowledge_base",
    "description": "Search the knowledge base",
    "input_schema": {"type": "object", "properties": {"query": {"type": "string"}}},
    "bridge": "knowledge_mcp",
    "endpoint": get_test_backend_url() + "/api/knowledge/mcp/search_knowledge_base",
    "features": ["search"],
    # #14523: real value from mcp_tool_permissions.TOOL_PERMISSIONS — every
    # role from "user" up holds this, so it stays permitted everywhere it was
    # implicitly permitted before declarations were enforced.
    "required_permission": "knowledge.read",
}


def _make_dispatcher_with_cache(*tools) -> MCPDispatcher:
    """Return a dispatcher pre-loaded with the given tool dicts."""
    d = MCPDispatcher()
    d._tool_cache = {t["name"]: t for t in tools}
    d._cache_loaded = True
    return d


# ---------------------------------------------------------------------------
# Cache lookup
# ---------------------------------------------------------------------------


def test_find_tool_returns_none_when_empty() -> None:
    """Empty cache should return None for any name."""
    d = MCPDispatcher()
    assert d.find_tool("search_knowledge_base") is None


def test_find_tool_returns_cached_tool() -> None:
    """After populating the cache manually, find_tool should return the entry."""
    d = _make_dispatcher_with_cache(_SAMPLE_TOOL)
    result = d.find_tool("search_knowledge_base")
    assert result is not None
    assert result["bridge"] == "knowledge_mcp"


# ---------------------------------------------------------------------------
# Dispatch — unknown tool
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dispatch_unknown_tool_returns_error() -> None:
    """Dispatching a tool not in cache should return success=False."""
    d = _make_dispatcher_with_cache()  # empty cache
    result = await d.dispatch("nonexistent_tool", {})
    assert result["success"] is False
    assert "nonexistent_tool" in result["result"]
    assert result["bridge"] is None


# ---------------------------------------------------------------------------
# Dispatch — successful bridge call
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dispatch_calls_bridge_endpoint() -> None:
    """A known tool should call the bridge endpoint and return success=True."""
    d = _make_dispatcher_with_cache(_SAMPLE_TOOL)

    mock_response = AsyncMock()
    mock_response.status = 200
    mock_response.json = AsyncMock(return_value={"results": ["doc1"]})
    mock_response.__aenter__ = AsyncMock(return_value=mock_response)
    mock_response.__aexit__ = AsyncMock(return_value=None)

    mock_session = MagicMock()
    mock_session.post = AsyncMock(return_value=mock_response)

    with patch("services.mcp_dispatch.get_http_client", return_value=mock_session):
        result = await d.dispatch("search_knowledge_base", {"query": "test"})

    assert result["success"] is True
    assert result["bridge"] == "knowledge_mcp"
    assert result["result"] == {"results": ["doc1"]}


# ---------------------------------------------------------------------------
# In-process bridge fallback — endpoint resolution (#18355)
# ---------------------------------------------------------------------------


def _bridge_session() -> MagicMock:
    response = AsyncMock()
    response.status = 200
    response.json = AsyncMock(return_value={"ok": True})
    response.__aenter__ = AsyncMock(return_value=response)
    response.__aexit__ = AsyncMock(return_value=None)
    session = MagicMock()
    session.post = AsyncMock(return_value=response)
    return session


@pytest.mark.asyncio
async def test_relative_bridge_endpoint_resolves_to_backend_origin() -> None:
    """A relative registry endpoint is posted to backend_url + path under EGRESS_POLICY."""
    from autobot_shared.http_egress_guard import EGRESS_POLICY
    from autobot_shared.ssot_config import config

    session = _bridge_session()
    with (
        patch("services.mcp_dispatch.get_http_client", return_value=session),
        patch("services.mcp_isolated_runtime.get_isolated_registry") as reg,
    ):
        reg.return_value.get_or_create = AsyncMock(return_value=None)
        result = await MCPDispatcher()._call_bridge("t", "database_mcp", "/api/database/mcp/database_execute", {})

    assert result["success"] is True
    assert session.post.await_args.args[0] == f"{config.backend_url.rstrip('/')}/api/database/mcp/database_execute"
    assert session.post.await_args.kwargs["guard_egress"] is EGRESS_POLICY


def test_absolute_bridge_endpoint_on_backend_origin_is_kept() -> None:
    from autobot_shared.ssot_config import config

    url = f"{config.backend_url.rstrip('/')}/api/x/mcp/t"
    assert MCPDispatcher._resolve_bridge_url(url) == url


def test_absolute_bridge_endpoint_on_foreign_origin_is_refused() -> None:
    with pytest.raises(ValueError):
        MCPDispatcher._resolve_bridge_url("http://evil.example/api/x/mcp/t")


@pytest.mark.asyncio
async def test_foreign_absolute_endpoint_fails_without_posting() -> None:
    session = _bridge_session()
    with (
        patch("services.mcp_dispatch.get_http_client", return_value=session),
        patch("services.mcp_isolated_runtime.get_isolated_registry") as reg,
    ):
        reg.return_value.get_or_create = AsyncMock(return_value=None)
        result = await MCPDispatcher()._call_bridge("t", "database_mcp", "http://evil.example/x", {})
    assert result["success"] is False
    session.post.assert_not_called()


# ---------------------------------------------------------------------------
# Dispatch — bridge error
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dispatch_handles_bridge_error() -> None:
    """When the bridge returns a non-200 status, success should be False."""
    d = _make_dispatcher_with_cache(_SAMPLE_TOOL)

    mock_response = AsyncMock()
    mock_response.status = 503
    mock_response.text = AsyncMock(return_value="Service Unavailable")
    mock_response.__aenter__ = AsyncMock(return_value=mock_response)
    mock_response.__aexit__ = AsyncMock(return_value=None)

    mock_session = MagicMock()
    mock_session.post = AsyncMock(return_value=mock_response)

    with patch("services.mcp_dispatch.get_http_client", return_value=mock_session):
        result = await d.dispatch("search_knowledge_base", {})

    assert result["success"] is False
    assert "503" in result["result"]
    assert result["bridge"] == "knowledge_mcp"


# ---------------------------------------------------------------------------
# Tool definitions
# ---------------------------------------------------------------------------


def test_get_tool_definitions_formats_correctly() -> None:
    """Tool definitions should include bridge prefix in description."""
    d = _make_dispatcher_with_cache(_SAMPLE_TOOL)
    defs = d.get_tool_definitions()
    assert len(defs) == 1
    defn = defs[0]
    assert defn["name"] == "search_knowledge_base"
    assert defn["description"].startswith("[knowledge_mcp]")
    assert "Search the knowledge base" in defn["description"]
    assert defn["parameters"] == _SAMPLE_TOOL["input_schema"]


# ---------------------------------------------------------------------------
# refresh_tool_cache — error handling
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_refresh_cache_handles_registry_unavailable() -> None:
    """refresh_tool_cache() should return 0 and not crash when registry is down."""
    d = MCPDispatcher()

    import aiohttp

    with patch(
        "services.mcp_dispatch.get_http_client",
        side_effect=aiohttp.ClientConnectionError("refused"),
    ):
        count = await d.refresh_tool_cache()

    assert count == 0
    assert d._cache_loaded is False


@pytest.mark.asyncio
async def test_refresh_cache_handles_non_200_response() -> None:
    """refresh_tool_cache() should return 0 when registry returns non-200."""
    d = MCPDispatcher()

    mock_response = AsyncMock()
    mock_response.status = 503
    mock_response.__aenter__ = AsyncMock(return_value=mock_response)
    mock_response.__aexit__ = AsyncMock(return_value=None)

    mock_session = MagicMock()
    mock_session.get = AsyncMock(return_value=mock_response)

    with patch("services.mcp_dispatch.get_http_client", return_value=mock_session):
        count = await d.refresh_tool_cache()

    assert count == 0
    assert not d._cache_loaded


@pytest.mark.asyncio
async def test_refresh_cache_populates_tool_dict() -> None:
    """refresh_tool_cache() should populate _tool_cache from registry response."""
    d = MCPDispatcher()

    registry_response = {
        "tools": [_SAMPLE_TOOL],
        "total_tools": 1,
    }
    mock_response = AsyncMock()
    mock_response.status = 200
    mock_response.json = AsyncMock(return_value=registry_response)
    mock_response.__aenter__ = AsyncMock(return_value=mock_response)
    mock_response.__aexit__ = AsyncMock(return_value=None)

    mock_session = MagicMock()
    mock_session.get = AsyncMock(return_value=mock_response)

    with patch("services.mcp_dispatch.get_http_client", return_value=mock_session):
        count = await d.refresh_tool_cache()

    assert count == 1
    assert d._cache_loaded is True
    assert "search_knowledge_base" in d._tool_cache


# ---------------------------------------------------------------------------
# Singleton
# ---------------------------------------------------------------------------


def test_get_mcp_dispatcher_returns_singleton() -> None:
    """get_mcp_dispatcher() should always return the same instance."""
    a = get_mcp_dispatcher()
    b = get_mcp_dispatcher()
    assert a is b


# ---------------------------------------------------------------------------
# Cache TTL (#2598)
# ---------------------------------------------------------------------------

_ADMIN_TOOL = {
    "name": "redis_client_list",
    "description": "List all Redis clients",
    "input_schema": {},
    "bridge": "redis_mcp",
    "endpoint": get_test_backend_url() + "/api/redis/mcp/client_list",
    "features": [],
    # #14523: real value from mcp_tool_permissions.TOOL_PERMISSIONS — admin-only.
    "required_permission": "mcp.manage",
}


@pytest.mark.asyncio
async def test_cache_ttl_triggers_refresh():
    """dispatch() should call refresh_tool_cache when cache is older than TTL (#2598)."""
    d = _make_dispatcher_with_cache(_SAMPLE_TOOL)
    # Wind back timestamp so TTL appears expired
    d._cache_timestamp = time.monotonic() - (d.CACHE_TTL_SECONDS + 1)

    refresh_called = []

    async def fake_refresh():
        refresh_called.append(True)
        d._cache_loaded = True
        d._cache_timestamp = time.monotonic()
        return 1

    d.refresh_tool_cache = fake_refresh  # type: ignore[method-assign]

    mock_response = AsyncMock()
    mock_response.status = 200
    mock_response.json = AsyncMock(return_value={"results": []})
    mock_response.__aenter__ = AsyncMock(return_value=mock_response)
    mock_response.__aexit__ = AsyncMock(return_value=None)
    mock_session = MagicMock()
    mock_session.post = AsyncMock(return_value=mock_response)

    with patch("services.mcp_dispatch.get_http_client", return_value=mock_session):
        await d.dispatch("search_knowledge_base", {})

    assert refresh_called, "Expected refresh_tool_cache to be called after TTL expiry"


@pytest.mark.asyncio
async def test_cache_ttl_does_not_refresh_when_fresh():
    """dispatch() should NOT call refresh_tool_cache when cache is still within TTL (#2598)."""
    d = _make_dispatcher_with_cache(_SAMPLE_TOOL)
    d._cache_timestamp = time.monotonic()  # just refreshed

    refresh_called = []

    async def fake_refresh():
        refresh_called.append(True)
        return 1

    d.refresh_tool_cache = fake_refresh  # type: ignore[method-assign]

    mock_response = AsyncMock()
    mock_response.status = 200
    mock_response.json = AsyncMock(return_value={"results": []})
    mock_response.__aenter__ = AsyncMock(return_value=mock_response)
    mock_response.__aexit__ = AsyncMock(return_value=None)
    mock_session = MagicMock()
    mock_session.post = AsyncMock(return_value=mock_response)

    with patch("services.mcp_dispatch.get_http_client", return_value=mock_session):
        await d.dispatch("search_knowledge_base", {})

    assert not refresh_called, "Expected no refresh when cache is fresh"


# ---------------------------------------------------------------------------
# RBAC filtering (#2598)
# ---------------------------------------------------------------------------


def test_get_tool_definitions_filters_admin_tools_for_user() -> None:
    """Admin-only tools should be hidden from role='user' (#2598)."""
    d = _make_dispatcher_with_cache(_SAMPLE_TOOL, _ADMIN_TOOL)
    defs = d.get_tool_definitions(role="user")
    names = [t["name"] for t in defs]
    assert "search_knowledge_base" in names
    assert "redis_client_list" not in names


def test_get_tool_definitions_shows_all_for_admin() -> None:
    """All tools including admin-only should be visible for role='admin' (#2598)."""
    d = _make_dispatcher_with_cache(_SAMPLE_TOOL, _ADMIN_TOOL)
    defs = d.get_tool_definitions(role="admin")
    names = [t["name"] for t in defs]
    assert "search_knowledge_base" in names
    assert "redis_client_list" in names


@pytest.mark.asyncio
async def test_dispatch_rejects_admin_tool_for_user() -> None:
    """dispatch() should return success=False for admin-only tool when role='user'
    (#2598, now enforced via the canonical `_would_deny` verdict — #14523)."""
    d = _make_dispatcher_with_cache(_ADMIN_TOOL)
    d._cache_timestamp = time.monotonic()  # keep cache fresh to avoid network call

    result = await d.dispatch("redis_client_list", {}, role="user")

    assert result["success"] is False
    assert "permission" in result["result"].lower()
    assert result["bridge"] is None


@pytest.mark.asyncio
async def test_dispatch_allows_admin_tool_for_admin() -> None:
    """#14523: the control case — admin still reaches the admin-only tool."""
    d = _make_dispatcher_with_cache(_ADMIN_TOOL)
    d._cache_timestamp = time.monotonic()
    d._call_bridge = AsyncMock(return_value={"success": True, "result": "ran", "bridge": "redis_mcp"})

    result = await d.dispatch("redis_client_list", {}, role="admin")

    assert result["success"] is True
    d._call_bridge.assert_awaited_once()


@pytest.mark.asyncio
async def test_dispatch_rejects_an_undeclared_tool() -> None:
    """#14523: a cached tool with no `required_permission` at all is refused,
    not silently dispatched — the runtime half of #13228 this issue closes."""
    undeclared = {**_SAMPLE_TOOL, "name": "mystery_tool", "required_permission": None}
    d = _make_dispatcher_with_cache(undeclared)
    d._cache_timestamp = time.monotonic()
    d._call_bridge = AsyncMock(return_value={"success": True, "result": "ran", "bridge": "knowledge_mcp"})

    result = await d.dispatch("mystery_tool", {}, role="admin")

    assert result["success"] is False
    assert "permission" in result["result"].lower()
    d._call_bridge.assert_not_called()
