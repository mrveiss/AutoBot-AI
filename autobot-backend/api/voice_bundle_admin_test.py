# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for per-user voice bundle assignment (GH#8605).

resolve_bundle_for_user opens its own session through the canonical
``user_management.database.db_session_context`` async context manager, so
that is the patch target here — the old ``database.session`` target named a
module that has never existed in this tree.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from testkit.canonical_gate import canonical_resolver, real_admin_gate

# ---------------------------------------------------------------------------
# resolve_bundle_for_user
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_resolve_bundle_user_override():
    """DB override wins over role default."""
    from api.redis_mcp.rbac import resolve_bundle_for_user

    mock_row = MagicMock()
    mock_row.fetchone.return_value = ("voice_extended",)
    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_session.execute = AsyncMock(return_value=mock_row)

    with patch("user_management.database.db_session_context", return_value=mock_session):
        bundle, resolution = await resolve_bundle_for_user("user-123", role="user")

    assert bundle == "voice_extended"
    assert resolution == "user_override"


@pytest.mark.asyncio
async def test_resolve_bundle_role_default_admin():
    """Admin role defaults to voice_admin when no DB override."""
    from api.redis_mcp.rbac import resolve_bundle_for_user

    mock_row = MagicMock()
    mock_row.fetchone.return_value = None
    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_session.execute = AsyncMock(return_value=mock_row)

    with patch("user_management.database.db_session_context", return_value=mock_session):
        bundle, resolution = await resolve_bundle_for_user("admin-1", role="admin")

    assert bundle == "voice_admin"
    assert resolution == "role_default"


@pytest.mark.asyncio
async def test_resolve_bundle_global_env_fallback():
    """Falls back to AUTOBOT_VOICE_TOOLSETS env when no override or role match."""
    from api.redis_mcp.rbac import resolve_bundle_for_user

    mock_row = MagicMock()
    mock_row.fetchone.return_value = None
    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_session.execute = AsyncMock(return_value=mock_row)

    import os

    with (
        patch("user_management.database.db_session_context", return_value=mock_session),
        patch.dict(os.environ, {"AUTOBOT_VOICE_TOOLSETS": "voice_extended"}),
    ):
        bundle, resolution = await resolve_bundle_for_user("user-99", role="unknown_role")

    assert bundle == "voice_extended"
    assert resolution == "global_env"


@pytest.mark.asyncio
async def test_resolve_bundle_role_default_user_without_own_setting():
    """A lookup that works and finds no row gives the role default."""
    from api.redis_mcp.rbac import resolve_bundle_for_user

    mock_row = MagicMock()
    mock_row.fetchone.return_value = None
    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_session.execute = AsyncMock(return_value=mock_row)

    with patch("user_management.database.db_session_context", return_value=mock_session):
        bundle, resolution = await resolve_bundle_for_user("user-42", role="user")

    assert (bundle, resolution) == ("voice_safe", "role_default")


# ---------------------------------------------------------------------------
# Admin endpoint: PUT /admin/voice/bundle/{user_id}
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_set_user_bundle_invalid_bundle():
    """Reject unknown bundle names."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api.voice_bundle_admin import bundle_admin_router
    from auth_middleware import get_current_user

    app = FastAPI()

    # Admin user seen by both the require_role() gate (#12704) and the
    # acting-user dependency, so validation runs and rejects the bad bundle.
    admin = {"username": "admin", "role": "admin", "user_id": "admin-1"}
    mock_auth = MagicMock()
    mock_auth.get_user_from_request.return_value = admin

    app.include_router(bundle_admin_router)
    app.dependency_overrides[get_current_user] = lambda: admin

    with canonical_resolver("auth_rbac.resolve_human_user", mock_auth):
        with TestClient(app) as client:
            resp = client.put(
                "/admin/voice/bundle/user-abc",
                json={"bundle_name": "voice_godmode"},
                headers={"Authorization": "Bearer fake"},
            )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_user_cannot_call_admin_bundle_endpoint_unauthenticated():
    """Admin endpoint must reject unauthenticated callers."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api.voice_bundle_admin import bundle_admin_router

    app = FastAPI()
    app.include_router(bundle_admin_router)

    # No authenticated user → the one admin gate (#16333) must reject.
    mock_auth = MagicMock()
    mock_auth.get_user_from_request.return_value = None

    with real_admin_gate(mock_auth) as wire:
        with wire(TestClient(app, raise_server_exceptions=False)) as client:
            resp = client.get("/admin/voice/bundle/user-abc")
    # Expect 401 or 403
    assert resp.status_code in (401, 403)


# ---------------------------------------------------------------------------
# list_realtime_tools with user_id
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_realtime_tools_uses_user_bundle():
    """list_realtime_tools should use per-user bundle when user_id provided."""
    from services.realtime_mcp_bridge import RealtimeMCPBridge

    bridge = RealtimeMCPBridge(is_admin=False)
    bridge._bundle = "voice_safe"  # global default

    fake_tool = MagicMock()
    fake_tool.name = "redis_get"

    with (
        patch.object(bridge, "_discover_tools", AsyncMock(return_value=[fake_tool])),
        patch(
            "api.redis_mcp.rbac.resolve_bundle_for_user",
            AsyncMock(return_value=("voice_extended", "user_override")),
        ),
        patch(
            "services.realtime_mcp_bridge._get_filter_tools_for_bundle",
            return_value=lambda tools, bundle, is_admin, disabled_tools=None: tools,
        ),
    ):
        result = await bridge.list_realtime_tools(user_id="user-1", role="user")

    assert len(result) == 1
    assert result[0].name == "redis_get"
