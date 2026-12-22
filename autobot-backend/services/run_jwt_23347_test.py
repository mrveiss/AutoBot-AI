# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23347: a user-bound run JWT reaches the MCP bridge routes only, and never authorises as an admin."""

from types import MethodType, SimpleNamespace
from unittest.mock import AsyncMock, patch

import jwt
import pytest
from fastapi import HTTPException
from starlette.requests import Request

from services.run_jwt import mint_run_jwt, run_jwt_path_allowed, run_jwt_principal
from tests.conftest import load_real_auth_middleware

SECRET = "unit-test-run-jwt-signing-secret-0123456789"  # pragma: allowlist secret
BOUND = {"run_id": "r1", "user_id": "u1", "user_role": "user", "scope": ["task:read"]}
UNBOUND = {"run_id": "r1", "scope": ["task:read"]}


@pytest.mark.parametrize(
    "path",
    ["/api/redis_mcp/mcp/tools", "/api/foo/mcp/x", "/api/runs/r1/refresh", "/api/mcp/tools"],
)
def test_a_user_bound_token_is_allowed_on_a_bridge_or_run_path(path):
    assert run_jwt_path_allowed(run_jwt_principal(BOUND), path)


@pytest.mark.parametrize("path", ["/api/foo/mcp/x", "/api/redis_mcp/mcp/tools"])
def test_a_non_user_bound_token_is_refused_on_a_bridge_path(path):
    assert not run_jwt_path_allowed(run_jwt_principal(UNBOUND), path)


@pytest.mark.parametrize("path", ["/api/admin/users", "/api/secrets/list", "/api/users/me", "/api/chat/send"])
def test_a_user_bound_token_is_refused_on_a_non_bridge_non_run_path(path):
    assert not run_jwt_path_allowed(run_jwt_principal(BOUND), path)


@pytest.mark.parametrize(
    "path",
    ["/api/foo/mcpx/", "/api/foo/bar/mcp/", "/api//mcp/", "/api/foo/../admin/users", "/API/foo/mcp/"],
)
def test_a_look_alike_path_is_refused_for_a_user_bound_token(path):
    assert not run_jwt_path_allowed(run_jwt_principal(BOUND), path)


def test_a_run_jwt_without_the_user_claim_keeps_the_run_role_and_is_not_user_bound():
    principal = run_jwt_principal(UNBOUND)
    assert principal["role"] == "run_jwt"
    assert not principal.get("user_bound")
    assert "user_id" not in principal


def test_a_user_claim_with_a_blank_role_gets_the_least_privilege_user_role():
    principal = run_jwt_principal({**BOUND, "user_role": ""})
    assert (principal["role"], principal["user_id"], principal["user_bound"]) == ("user", "u1", True)


def test_a_user_claim_carries_its_own_role():
    assert run_jwt_principal({**BOUND, "user_role": "viewer"})["role"] == "viewer"


def _request(token: str) -> Request:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/audit/operations",
        "query_string": b"",
        "headers": [(b"authorization", f"Bearer {token}".encode())],
    }
    return Request(scope)


def _middleware_sharing_the_secret(real):
    """The worst case: the user-JWT verifier holds the same key the run JWT is signed with."""
    middleware = SimpleNamespace(
        enable_auth=True,
        verify_jwt_token=lambda token: jwt.decode(token, SECRET, algorithms=["HS256"], options={"verify_aud": False}),
        _extract_user_from_session=lambda _request: None,
        _extract_user_from_dev_header=lambda _request: None,
    )
    middleware._extract_user_from_jwt = MethodType(real.AuthenticationMiddleware._extract_user_from_jwt, middleware)
    middleware.get_user_from_request = MethodType(real.AuthenticationMiddleware.get_user_from_request, middleware)
    return middleware


@pytest.mark.asyncio
async def test_a_user_bound_run_jwt_claiming_admin_is_refused_by_the_admin_gate(monkeypatch):
    """check_admin_permission resolves humans only: a run JWT (admin role claim) is 401, even on a shared key."""
    monkeypatch.setenv("RUN_JWT_SECRET", SECRET)
    with patch("services.run_jwt._ttl", return_value=300):
        token = mint_run_jwt("r1", "t1", "agent-1", "tenant-1", ["task:read"], user_id="u1", user_role="admin")
    real = load_real_auth_middleware()
    monkeypatch.setattr(real, "get_auth_middleware", lambda: _middleware_sharing_the_secret(real))
    monkeypatch.setattr(real, "admit_opted_in_service", AsyncMock(return_value=None))
    with pytest.raises(HTTPException) as refused:
        await real.check_admin_permission(_request(token))
    assert refused.value.status_code == 401
