# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23347: a user-bound run JWT reaches the listed bridge routes only, and never authorises as an admin."""

import ast
from pathlib import Path
from types import MethodType, SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import jwt
import pytest
from fastapi import HTTPException
from starlette.requests import Request

from api.prometheus_mcp import PROMETHEUS_MCP_TOOL_DEFINITIONS
from api.redis_mcp.tools import get_all_tools
from autobot_shared.auth.jwt_core import JWTDecodeError
from services.mcp_tool_routes import GET_TOOLS
from services.run_jwt import (
    RUN_JWT_BRIDGE_ROUTES,
    mint_run_jwt,
    refresh_run_jwt,
    run_jwt_path_allowed,
    run_jwt_principal,
    validate_unbound_run_jwt,
)
from tests.conftest import load_real_auth_middleware

SECRET = "unit-test-run-jwt-signing-secret-0123456789"  # pragma: allowlist secret
BOUND = {"run_id": "r1", "user_id": "u1", "user_role": "user", "scope": ["task:read"]}
UNBOUND = {"run_id": "r1", "scope": ["task:read"]}


_PREFIX_ROUTES = [
    "/api/runs/r1/jwt/refresh",
    "/api/mcp/tools",
    "/api/mcp/tool",
    "/api/mcp/bridges/redis/disable",
    "/api/mcp/cache/invalidate",
    "/api/mcp/external_servers",
    "/api/mcp/external_servers/s1",
]


@pytest.mark.parametrize("path", RUN_JWT_BRIDGE_ROUTES)
def test_a_user_bound_token_is_allowed_on_every_listed_bridge_route(path):
    assert run_jwt_path_allowed(run_jwt_principal(BOUND), path)


@pytest.mark.parametrize("path", _PREFIX_ROUTES)
def test_the_run_and_mcp_prefixes_admit_an_unbound_token_and_refuse_a_user_bound_one(path):
    assert run_jwt_path_allowed(run_jwt_principal(UNBOUND), path)
    assert not run_jwt_path_allowed(run_jwt_principal(BOUND), path)


@pytest.mark.parametrize("path", ["/api/redis/mcp/redis_get", "/api/manual/mcp/lookup_man_page"])
def test_a_non_user_bound_token_is_refused_on_a_bridge_path(path):
    assert not run_jwt_path_allowed(run_jwt_principal(UNBOUND), path)


@pytest.mark.parametrize("path", ["/api/admin/users", "/api/secrets/list", "/api/users/me", "/api/chat/send"])
def test_a_user_bound_token_is_refused_on_a_non_bridge_path(path):
    assert not run_jwt_path_allowed(run_jwt_principal(BOUND), path)


@pytest.mark.parametrize(
    "path",
    [
        "/api/redis/mcp/redis_get/",
        "/api/redis/mcp/redis_get_all",
        "/api/redis/mcp/redis",
        "/api/redis/mcpx/redis_get",
        "/api/xredis/mcp/redis_get",
        "/api/redis_x/mcp/redis_get",
        "/x/api/redis/mcp/redis_get",
        "/API/redis/mcp/redis_get",
        "/api/redis/mcp/redis_get/../../../admin/users",
    ],
)
def test_a_look_alike_path_is_refused_for_a_user_bound_token(path):
    assert not run_jwt_path_allowed(run_jwt_principal(BOUND), path)


@pytest.mark.parametrize("path", ["/api/newbridge/mcp/do_it", "/api/redis/mcp/redis_flushall", "/api/redis/mcp/call"])
def test_a_route_that_is_not_on_the_list_is_refused(path):
    assert not run_jwt_path_allowed(run_jwt_principal(BOUND), path)


_BACKEND = Path(__file__).resolve().parents[1]


def _methods(call: ast.Call) -> tuple[str, ...]:
    """POST, and GET for the few tools served by one (#22474)."""
    first = call.args[0] if call.args else None
    is_get_tool = isinstance(first, ast.Constant) and str(first.value).rsplit("/", 1)[-1] in GET_TOOLS
    return ("post", "get") if is_get_tool else ("post",)


def _mounted_post_routes() -> list[str]:
    """The POST paths of the routers ``_get_mcp_routers`` mounts, read from source (no app is built)."""
    core = ast.parse((_BACKEND / "initialization/router_registry/core_routers.py").read_text(encoding="utf-8"))
    modules = {a.asname: n.module for n in core.body if isinstance(n, ast.ImportFrom) for a in n.names if a.asname}
    mounts = next(n for n in core.body if isinstance(n, ast.FunctionDef) and n.name == "_get_mcp_routers")
    routes = []
    for entry in next(n for n in ast.walk(mounts) if isinstance(n, ast.List)).elts:
        source = _BACKEND / modules[entry.elts[0].id].replace(".", "/")
        source = source / "router.py" if source.is_dir() else source.with_suffix(".py")
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", "") in _methods(node) and node.args:
                if isinstance(node.args[0], ast.Constant):
                    routes.append(f"/api{entry.elts[1].value}{node.args[0].value}")
    return routes


def test_every_listed_route_resolves_to_a_mounted_post_route():
    mounted = _mounted_post_routes()
    stale = [
        path
        for path in RUN_JWT_BRIDGE_ROUTES
        if path not in mounted and f"{path.rsplit('/', 1)[0]}/{{tool_name}}" not in mounted
    ]
    assert not stale


@pytest.mark.parametrize(
    ("router", "tools"),
    [("redis", [t.name for t in get_all_tools()]), ("prometheus", [d[0] for d in PROMETHEUS_MCP_TOOL_DEFINITIONS])],
)
def test_the_listed_names_of_a_catch_all_router_are_its_tools(router, tools):
    """``/mcp/{tool_name}`` resolves any name, so those routers are pinned to their tool definitions."""
    listed = {p.rsplit("/", 1)[1] for p in RUN_JWT_BRIDGE_ROUTES if p.startswith(f"/api/{router}/")}
    assert listed == set(tools)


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
    )
    middleware._extract_user_from_jwt = MethodType(real.AuthenticationMiddleware._extract_user_from_jwt, middleware)
    middleware.get_user_from_request = MethodType(real.AuthenticationMiddleware.get_user_from_request, middleware)
    return middleware


@pytest.mark.asyncio
async def test_a_user_bound_run_jwt_claiming_admin_is_refused_by_the_admin_gate(monkeypatch):
    """Off the listed bridge routes check_admin_permission resolves humans only: a run JWT is 401 (#22474)."""
    monkeypatch.setenv("RUN_JWT_SECRET", SECRET)
    with patch("services.run_jwt._ttl", return_value=300):
        token = mint_run_jwt("r1", "t1", "agent-1", "tenant-1", ["task:read"], user_id="u1", user_role="admin")
    real = load_real_auth_middleware()
    monkeypatch.setattr(real, "get_auth_middleware", lambda: _middleware_sharing_the_secret(real))
    monkeypatch.setattr(real, "admit_opted_in_service", AsyncMock(return_value=None))
    with pytest.raises(HTTPException) as refused:
        await real.check_admin_permission(_request(token))
    assert refused.value.status_code == 401


async def _refresh(monkeypatch, user):
    """Refresh a token carrying *user* claims, past signature and denylist checks."""
    monkeypatch.setenv("RUN_JWT_SECRET", SECRET)
    claims = {"jti": "old", "run_id": "r1", "scope": ["task:read"], **user}
    redis = MagicMock(set=AsyncMock(return_value=True))
    with (
        patch("services.run_jwt._ttl", return_value=300),
        patch("services.run_jwt.validate_run_jwt", AsyncMock(return_value=claims)),
        patch("services.run_jwt.get_async_redis_client", AsyncMock(return_value=redis)),
    ):
        return await refresh_run_jwt("presented-token", "r1")


@pytest.mark.asyncio
async def test_refreshing_an_unbound_token_gains_no_user_binding(monkeypatch):
    token = await _refresh(monkeypatch, {})
    fresh = jwt.decode(token, SECRET, algorithms=["HS256"], options={"verify_aud": False})
    assert not {"user_id", "user_role"} & set(fresh)


@pytest.mark.asyncio
async def test_a_user_bound_token_cannot_be_refreshed(monkeypatch):
    """The refresh route is under ``/api/runs/``, which is not on the named list."""
    with pytest.raises(JWTDecodeError):
        await _refresh(monkeypatch, {"user_id": "u1", "user_role": "user"})


@pytest.mark.asyncio
async def test_the_mcp_server_route_refuses_a_user_bound_token(monkeypatch):
    """``POST /api/mcp/tool`` takes a run JWT in ``params``, outside ``get_current_user``."""
    monkeypatch.setenv("RUN_JWT_SECRET", SECRET)
    with patch("services.run_jwt._ttl", return_value=300):
        token = mint_run_jwt("r1", "t1", "agent-1", "tenant-1", ["task:read"], user_id="u1", user_role="user")
    with patch("services.run_jwt._is_denied", AsyncMock(return_value=False)):
        with pytest.raises(JWTDecodeError):
            await validate_unbound_run_jwt(token)
