# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#22144: the five routes the main backend's VNC registry client calls accept the internal service key.

`services.auth` is stubbed by the suite's conftest, so the real dependency is compiled from source.
A human still needs an admin session (`get_current_user`); the general service JWT is not widened.
"""

from __future__ import annotations

import ast
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Awaitable, Callable

import pytest

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT / "tests" / "api"))
from _real_auth_import import load_real_auth  # noqa: E402
from _real_orm_import import import_modules_with_real_orm  # noqa: E402

# The suite's root conftest stubs ``models.schemas`` and sqlalchemy, and a stubbed ``ServiceActionRequest`` is not a
# valid FastAPI response field. The real routers are imported once, against the real ORM, and held here;
# ``sys.modules`` is put back afterwards, so no stub leaks either way (#23533).
roles_mod, guard_mod, services_mod, mounts_mod = import_modules_with_real_orm(
    ("api.roles", "api.service_action_guard", "api.services", "api.node_service_mounts")
)
_KEY = "k" * 32


def _gate(name: str = "get_current_user_or_registry_service"):
    src = (_ROOT / "services" / "auth.py").read_text(encoding="utf-8")
    wanted = ("_internal_key_or_user", name)
    fns = [n for n in ast.parse(src).body if getattr(n, "name", "") in wanted]
    seen = {}

    async def get_current_user(credentials, request=None):
        seen["credentials"] = credentials
        return {"sub": "admin"}

    class _HTTPException(Exception):
        def __init__(self, status_code, detail, headers=None):
            self.status_code = status_code

    async def _enforce(request, user, permissions):
        seen["enforced"] = (request, user, permissions)
        if seen.get("deny"):
            raise _HTTPException(403, "denied")
        return {**user, "enforced": True}

    ns = {
        "verify_internal_api_key": lambda provided: provided == _KEY,
        "get_current_user": get_current_user,
        "HTTPException": _HTTPException,
        "status": SimpleNamespace(HTTP_401_UNAUTHORIZED=401),
        "HTTPAuthorizationCredentials": object,
        "Header": lambda *a, **k: None,
        "Depends": lambda *a, **k: None,
        "_optional_security": None,
        "Callable": Callable,
        "Awaitable": Awaitable,
        "Request": object,
        "Permission": SimpleNamespace(SERVICE_MANAGEMENT="service.management"),
        "_permission_gate": SimpleNamespace(enforce=_enforce),
    }
    exec(compile(ast.Module(fns, []), "auth.py", "exec"), ns)
    return ns[name], seen


def test_the_internal_key_authenticates_the_machine_caller() -> None:
    gate, seen = _gate()
    assert asyncio.run(gate(_KEY, None)) == {"internal_service": True, "role": "service"}
    assert "credentials" not in seen  # no session check ran


def test_a_human_session_still_goes_through_get_current_user() -> None:
    gate, seen = _gate()
    assert asyncio.run(gate("wrong", "bearer")) == {"sub": "admin"}
    assert seen["credentials"] == "bearer"


def test_no_key_and_no_session_is_401() -> None:
    gate, _ = _gate()
    with pytest.raises(Exception) as exc:
        asyncio.run(gate(None, None))
    assert exc.value.status_code == 401


def test_exactly_the_registry_routes_use_the_gate() -> None:
    vnc = (_ROOT / "api" / "vnc.py").read_text(encoding="utf-8")
    nodes = (_ROOT / "api" / "nodes.py").read_text(encoding="utf-8")
    assert vnc.count("Depends(get_current_user_or_registry_service)") == 4
    assert nodes.count("Depends(get_current_user_or_registry_service)") == 1


def test_extra_gate_is_awaited_with_the_user_and_its_result_returned() -> None:
    gate, _ = _gate()
    calls = []

    async def extra(user):
        calls.append(user)
        return {"gated": True}

    assert asyncio.run(gate.__globals__["_internal_key_or_user"]("wrong", "bearer", extra)) == {"gated": True}
    assert calls == [{"sub": "admin"}]


def test_extra_gate_403_propagates() -> None:
    gate, _ = _gate()

    async def extra(user):
        raise gate.__globals__["HTTPException"](403, "denied")

    with pytest.raises(Exception) as exc:
        asyncio.run(gate.__globals__["_internal_key_or_user"]("wrong", "bearer", extra))
    assert exc.value.status_code == 403


def test_internal_key_short_circuits_before_extra_gate() -> None:
    gate, seen = _gate()
    called = []

    async def extra(user):
        called.append(user)
        return user

    out = asyncio.run(gate.__globals__["_internal_key_or_user"](_KEY, None, extra))
    assert out == {"internal_service": True, "role": "service"} and not called and "credentials" not in seen


def test_service_management_dependency_enforces_the_permission_for_a_human() -> None:
    gate, seen = _gate("require_service_management_or_internal")
    out = asyncio.run(gate("req", "wrong", "bearer"))
    assert out == {"sub": "admin", "enforced": True}
    assert seen["enforced"] == ("req", {"sub": "admin"}, ("service.management",))


def test_service_management_dependency_propagates_a_403_and_lets_the_key_through() -> None:
    gate, seen = _gate("require_service_management_or_internal")
    assert asyncio.run(gate("req", _KEY, None)) == {"internal_service": True, "role": "service"}
    assert "enforced" not in seen
    seen["deny"] = True
    with pytest.raises(Exception) as exc:
        asyncio.run(gate("req", "wrong", "bearer"))
    assert exc.value.status_code == 403


# --- #23533: the real routers, mounted as main.py mounts them ---------------------------------------------------


def test_main_mounts_the_real_routers_through_the_one_helper_with_those_gates() -> None:
    main = (_ROOT / "main.py").read_text(encoding="utf-8")
    assert "mount_backend_read_routers(app, _SM, _SM_OR_AGENT)" in main
    assert "_SM = [Depends(require_service_management)]" in main
    assert "_SM_OR_AGENT = [Depends(require_service_management_or_internal)]" in main


def _real_router_app(monkeypatch):
    """The REAL services and roles routers, mounted by the helper ``main.py`` uses, with the real gates.

    ``services.auth`` is stubbed in this suite, so each auth callable the routers bound at import is overridden
    with its real counterpart; the mounts and the route-level dependencies are the production ones.
    """
    import secrets as _secrets

    import fastapi

    auth = load_real_auth(_secrets.token_hex(32))
    monkeypatch.setenv("AUTOBOT_INTERNAL_API_KEY", _KEY)
    app = fastapi.FastAPI()
    for module in (roles_mod, guard_mod, services_mod):
        for name in (
            "get_current_user",
            "get_current_user_or_registry_service",
            "require_service_management",
            "require_service_management_or_internal",
        ):
            if hasattr(module, name):
                app.dependency_overrides[getattr(module, name)] = getattr(auth, name)

    async def _empty_db():
        from unittest.mock import AsyncMock, MagicMock

        result = MagicMock()
        result.scalar.return_value = 0
        result.scalars.return_value.all.return_value = []
        yield MagicMock(execute=AsyncMock(return_value=result))

    app.dependency_overrides[services_mod.get_db] = _empty_db
    app.dependency_overrides[roles_mod.get_db] = _empty_db
    mounts_mod.mount_backend_read_routers(
        app,
        [fastapi.Depends(auth.require_service_management)],
        [fastapi.Depends(auth.require_service_management_or_internal)],
    )
    return app


def test_the_real_routers_admit_a_key_only_read_and_refuse_a_key_only_action(monkeypatch) -> None:
    """#23533 on the real routers: a wrong mount here is the defect, and a stand-in route cannot show it."""
    from unittest.mock import AsyncMock, patch

    from fastapi.testclient import TestClient

    client = TestClient(_real_router_app(monkeypatch), raise_server_exceptions=False)
    key = {"X-Internal-API-Key": _KEY}
    listing = AsyncMock(return_value=None)
    with (
        patch.object(services_mod, "_get_node_or_404", listing),
        patch.object(roles_mod, "get_role_owners", AsyncMock(return_value={})),
    ):
        assert client.get("/api/nodes/n1/services", headers=key).status_code == 200
        assert client.get("/api/roles/owners", headers=key).status_code == 200
    for action in ("start", "stop", "restart"):
        assert client.post(f"/api/nodes/n1/services/redis-stack-server/{action}", headers=key).status_code in (401, 403)
