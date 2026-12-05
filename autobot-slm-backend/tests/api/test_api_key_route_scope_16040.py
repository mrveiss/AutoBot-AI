# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""API keys over HTTP: allowed only where declared, refused with 403 elsewhere, always audited (#16040, #16294).

``require_key_permission`` is exercised over HTTP. The ``X-API-Key`` header goes
through the real ``get_api_key_user`` (key validation, owner lookup, grace-period
check, payload) and then the real ``permission_allowed``. Only the two database
edges are stood in for: ``APIKeyService.validate_key`` and the owner lookup.

The app also runs the real ``ApiKeyAllowListMiddleware``. Owner ruling on #16294
(2026-09-18): a key is accepted only on routes that declare a key permission, and
refused with 403 everywhere else, even when its scopes would allow the action. The
production allow-list ships empty, so the declared routes here are test routes, as
the owner ruled for #16040 AC4 and AC6 on 2026-09-11. Every decision on a key request
is audited as one; the audit writer is the one stand-in added for that.
"""

import secrets
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import fastapi
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _real_auth_import import load_real_auth  # noqa: E402

from autobot_shared.auth.key_scopes import scope_granted  # noqa: E402
from autobot_shared.auth.permissions import Permission  # noqa: E402
from middleware.api_key_allow_list import ApiKeyAllowListMiddleware  # noqa: E402
from services.api_key_audit import AuditUnavailable  # noqa: E402
from services.api_key_authority import API_KEY_SCOPES_ENFORCED_FROM  # noqa: E402

_auth = load_real_auth(secrets.token_hex(32))
_KEY = "ak_test_plaintext"
#: A day after the configured enforcement cutoff, so the key is held to its scopes (no AC5 grace).
_AFTER_ENFORCEMENT = datetime.fromisoformat(API_KEY_SCOPES_ENFORCED_FROM).replace(tzinfo=timezone.utc) + timedelta(
    days=1
)


def _app() -> fastapi.FastAPI:
    app = fastapi.FastAPI()

    @app.get("/knowledge")
    async def read(caller: dict = fastapi.Depends(_auth.require_key_permission(Permission.KNOWLEDGE_READ))):
        return {"sub": caller["sub"]}

    @app.post("/knowledge")
    async def write(caller: dict = fastapi.Depends(_auth.require_key_permission(Permission.KNOWLEDGE_WRITE))):
        return {"sub": caller["sub"]}

    @app.put("/settings")
    async def configure(caller: dict = fastapi.Depends(_auth.require_key_permission(Permission.ADMIN_CONFIG_WRITE))):
        return {"sub": caller["sub"]}

    @app.get("/session")  # an ordinary session route: not on the key allow-list
    async def session_only(caller: dict = fastapi.Depends(_auth.get_current_user)):
        return {"sub": caller["sub"]}

    @app.get("/open")  # needs no credential at all: still not a place for a key
    async def open_route():
        return {"ok": True}

    async def _no_db():
        yield None

    app.dependency_overrides[_auth.get_slm_db] = _no_db
    app.add_middleware(ApiKeyAllowListMiddleware)
    return app


def _api_key(scopes: list) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        key_prefix="ak_test",
        scopes=scopes,
        created_at=_AFTER_ENFORCEMENT,
        has_scope=lambda scope: scope_granted(scopes, scope),  # what APIKey.has_scope delegates to
    )


@pytest.fixture
def call(monkeypatch):
    """Send one request as a key holding *scopes*, owned by an admin or a plain user.

    ``call.audit`` records every key-request audit row, from the dependency and the
    middleware alike; ``call.service`` is the last call's key service.
    """
    audit = AsyncMock()
    monkeypatch.setattr(_auth, "audit_key_request", audit)
    monkeypatch.setattr("middleware.api_key_allow_list.audit_key_request", audit)

    def _call(method: str, path: str, *, scopes=("knowledge:read",), owner_admin=True, key=_KEY, known=True):
        service = MagicMock()
        service.return_value.validate_key = AsyncMock(return_value=_api_key(list(scopes)) if known else None)
        _call.service = service
        for name, attr, value in (
            ("user_management.services.api_key_service", "APIKeyService", service),
            ("user_management.services.base_service", "TenantContext", MagicMock()),
        ):
            module = ModuleType(name)
            setattr(module, attr, value)
            monkeypatch.setitem(sys.modules, name, module)
        owner = SimpleNamespace(username="owner", is_platform_admin=owner_admin)
        headers = {"X-API-Key": key} if key else {}
        with patch.object(_auth, "_get_user_for_api_key", AsyncMock(return_value=owner)):
            return TestClient(_app()).request(method, path, headers=headers)

    _call.audit = audit
    return _call


def _audited(call) -> dict:
    """The keyword arguments of the last key-request audit row."""
    assert call.audit.await_count, "no key-request audit row was written"
    return call.audit.await_args.kwargs


def test_a_narrow_key_is_refused_an_out_of_scope_route_with_403(call):
    """#16040 AC6. The owner is an admin and holds knowledge.write; the key does not, so it is refused."""
    response = call("POST", "/knowledge")

    assert response.status_code == 403, response.text
    assert "knowledge.write" in response.json()["detail"]


def test_the_control_the_same_key_is_allowed_its_in_scope_route(call):
    response = call("GET", "/knowledge")

    assert response.status_code == 200, response.text
    assert response.json() == {"sub": "owner"}


def test_a_key_never_exceeds_its_owner(call):
    """A plain user's key carrying ``admin:*`` still cannot do what its owner cannot: nothing, since #20631."""
    assert call("PUT", "/settings", scopes=("admin:*",), owner_admin=False).status_code == 403
    assert call("GET", "/knowledge", scopes=("admin:*",), owner_admin=False).status_code == 403


def test_a_non_admins_key_is_refused_and_audited_even_in_scope_20631(call):
    """#20631: the scope would allow it; the owner is what is refused. An admin's same key is the control."""
    assert call("GET", "/knowledge", owner_admin=True).status_code == 200

    response = call("GET", "/knowledge", owner_admin=False)

    assert response.status_code == 403, response.text
    assert response.json()["detail"] == _auth.NON_ADMIN_KEY_DETAIL
    row = _audited(call)
    assert (row["action"], row["allowed"], row["status"]) == ("api_key_refused_owner", False, 403)
    assert row["username"] == "owner" and row["api_key_id"] and row["presented_key"] == _KEY


def test_a_non_admins_key_is_refused_503_when_the_refusal_cannot_be_audited_20631(call):
    call.audit.side_effect = AuditUnavailable("down")

    assert call("GET", "/knowledge", owner_admin=False).status_code == 503


@pytest.mark.parametrize(("key", "known"), [(None, True), (_KEY, False)], ids=["no key", "unknown key"])
def test_a_missing_or_unknown_key_is_401_not_403(call, key, known):
    """Not authenticated is 401. 403 is kept for an authenticated key that lacks the scope."""
    assert call("GET", "/knowledge", key=key, known=known).status_code == 401


@pytest.mark.parametrize("path", ["/session", "/open"])
def test_a_key_is_refused_with_403_on_a_route_that_does_not_accept_keys(call, path):
    """#16294: refused off the allow-list even though an ``admin:*`` key on an admin's account would pass."""
    response = call("GET", path, scopes=("admin:*",))

    assert response.status_code == 403, response.text
    assert response.json()["detail"] == "API keys are not accepted on this route"
    call.service.return_value.validate_key.assert_not_awaited()  # never validated: validity is irrelevant here
    assert _audited(call)["action"] == "api_key_refused_off_allow_list"


def test_the_controls_without_a_key_those_routes_answer_as_before(call):
    """The middleware acts on a key only: a session route still asks for a session, an open one answers."""
    assert call("GET", "/session", key=None).status_code == 401
    assert call("GET", "/open", key=None).status_code == 200
    call.audit.assert_not_awaited()


@pytest.mark.parametrize(
    ("method", "path", "known", "expected"),
    [
        ("GET", "/knowledge", True, {"action": "api_key_request", "allowed": True, "status": 200}),
        ("POST", "/knowledge", True, {"action": "api_key_refused_scope", "allowed": False, "status": 403}),
        ("GET", "/knowledge", False, {"action": "api_key_rejected", "allowed": False, "status": 401}),
    ],
    ids=["allowed", "scope refused", "key rejected"],
)
def test_every_decision_on_a_key_request_is_audited_as_one(call, method, path, known, expected):
    """#16294: key requests are audited distinctly: each row names the decision and, once known, the key."""
    call(method, path, known=known)

    row = _audited(call)
    assert {k: row[k] for k in expected} == expected
    assert row["presented_key"] == _KEY
    if known:
        assert row["api_key_id"] and row["permission"] in ("knowledge.read", "knowledge.write")


@pytest.mark.parametrize(
    ("method", "path", "known"),
    [("GET", "/session", True), ("GET", "/knowledge", True), ("GET", "/knowledge", False)],
    ids=["middleware: off the list", "dependency: key decision", "dependency: key rejected"],
)
def test_a_failed_audit_write_is_an_explicit_503_never_a_bare_500(call, method, path, known):
    """66's review of #16989: the SLM has no exception handler for it, and the middleware sits outside one."""
    call.audit.side_effect = AuditUnavailable("down")

    response = call(method, path, known=known)

    assert response.status_code == 503, response.text
    assert "audit" in response.json()["detail"]


def test_an_unreadable_route_shape_refuses_a_keyed_request_with_403_and_audits_it(call, caplog):
    """#22136: RouteShapeError on a keyed request is the normal refusal, not a bare 500."""
    from autobot_shared.api_routing.router_routes import RouteShapeError

    with (
        patch("middleware.api_key_allow_list.accepts_api_key", side_effect=RouteShapeError("matcher gone")),
        caplog.at_level("ERROR"),
    ):
        response = call("GET", "/knowledge", scopes=("admin:*",))

    assert response.status_code == 403, response.text
    assert response.json()["detail"] == "API keys are not accepted on this route"
    assert _audited(call)["action"] == "api_key_refused_off_allow_list"
    assert "matcher gone" in caplog.text and _KEY not in caplog.text


# --- #22136: accepts_api_key resolves the concrete route through deferred includes --


def _nested_included_app() -> fastapi.FastAPI:
    """A key-declaring route and a sibling without, two include levels deep (the deferred shape on fastapi>=0.139)."""
    declared = fastapi.APIRouter(
        dependencies=[fastapi.Depends(_auth.require_key_permission(Permission.KNOWLEDGE_READ))]
    )
    declared.add_api_route("/read", lambda: None, methods=["GET"])
    plain = fastapi.APIRouter()
    plain.add_api_route("/read", lambda: None, methods=["GET"])
    middle = fastapi.APIRouter()
    middle.include_router(declared, prefix="/declared")
    middle.include_router(plain, prefix="/plain")
    app = fastapi.FastAPI()
    app.include_router(middle, prefix="/v1")
    return app


def _scope(path: str) -> dict:
    return {"type": "http", "path": path, "root_path": "", "method": "GET", "headers": []}


def test_a_nested_included_route_declaring_a_key_permission_accepts_a_key_22136():
    from services.api_key_routes import accepts_api_key

    assert accepts_api_key(_nested_included_app(), _scope("/v1/declared/read")) is True


def test_the_contrast_a_sibling_without_the_declaration_refuses_a_key_22136():
    from services.api_key_routes import accepts_api_key

    app = _nested_included_app()
    assert accepts_api_key(app, _scope("/v1/plain/read")) is False
    assert accepts_api_key(app, _scope("/v1/missing")) is False


def test_an_include_time_declaration_accepts_a_key_22136():
    from services.api_key_routes import accepts_api_key

    child = fastapi.APIRouter()
    child.add_api_route("/read", lambda: None, methods=["GET"])
    app = fastapi.FastAPI()
    guard = fastapi.Depends(_auth.require_key_permission(Permission.KNOWLEDGE_READ))
    app.include_router(child, prefix="/c", dependencies=[guard])
    assert accepts_api_key(app, _scope("/c/read")) is True
