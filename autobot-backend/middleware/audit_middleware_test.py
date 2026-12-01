# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The audit middleware records the authenticated principal's id as the actor (#22338) and, for a failed request,
who and why (#22622): the actor is read after authentication, never from a client header, an unauthenticated
caller is ``anonymous`` (never ``system``), and every non-2xx or raised outcome carries a reason."""

import asyncio
import sys
from types import SimpleNamespace

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

import auth_service_opt_in
from middleware import audit_middleware
from middleware.audit_actor import record_principal
from testkit.canonical_gate import HUMAN_PRINCIPAL, NAME_ONLY_PRINCIPAL, SERVICE_PRINCIPAL
from tests.conftest import load_real_auth_middleware

# The REAL gate, not the conftest stub: these tests pin what the real resolvers record (#22622)
auth_middleware = load_real_auth_middleware()
_AM = auth_middleware.AuthenticationMiddleware

_SPOOF = {"X-User-ID": "victim-1", "X-Username": "victim"}


def _request_with(principal, headers=None):
    return SimpleNamespace(state=SimpleNamespace(audit_principal=principal), headers=headers or {})


async def _authenticate(request: Request):
    record_principal(request, HUMAN_PRINCIPAL)


def _app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(audit_middleware.AuditMiddleware)

    @app.post("/api/t/ok", dependencies=[Depends(_authenticate)])
    async def ok():
        return {"ok": True}

    @app.post("/api/t/forbidden", dependencies=[Depends(_authenticate)])
    async def forbidden():
        raise HTTPException(status_code=403, detail="no")

    @app.post("/api/t/anon")
    async def anon():
        raise HTTPException(status_code=401, detail="Authentication required")

    @app.post("/api/t/timeout", dependencies=[Depends(_authenticate)])
    async def timeout():
        return JSONResponse({"detail": "upstream"}, status_code=504)

    @app.post("/api/t/crash", dependencies=[Depends(_authenticate)])
    async def crash():
        raise RuntimeError("token=abc123")

    return app


def _post(monkeypatch, path, headers=None):
    """Drive one POST through the real middleware and return the kwargs ``_log_audit`` received."""
    calls = []

    async def _record(self, **kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(audit_middleware.AuditMiddleware, "_log_audit", _record)

    async def _run():
        transport = httpx.ASGITransport(app=_app(), raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            await client.post(path, headers=headers or {})
        await asyncio.sleep(0.05)

    asyncio.run(_run())
    assert len(calls) == 1
    return calls[0]


def test_the_actor_is_the_id_and_an_admitted_service_is_its_name():
    assert audit_middleware._extract_user(_request_with(HUMAN_PRINCIPAL)) == "u-123"
    middleware = object.__new__(audit_middleware.AuditMiddleware)
    assert middleware._get_user_from_request(_request_with(HUMAN_PRINCIPAL)) == "u-123"
    assert middleware._get_user_from_request(_request_with(SERVICE_PRINCIPAL)) == "service:ci-runner"


def test_an_identity_less_principal_is_anonymous_not_system():
    middleware = object.__new__(audit_middleware.AuditMiddleware)
    assert middleware._get_user_from_request(_request_with(NAME_ONLY_PRINCIPAL)) == "anonymous"
    assert middleware._get_user_from_request(_request_with({})) == "anonymous"
    assert audit_middleware._extract_user(_request_with(NAME_ONLY_PRINCIPAL)) == "anonymous"


def test_the_authenticated_caller_is_the_actor_even_though_auth_runs_after_the_middleware_starts(monkeypatch):
    call = _post(monkeypatch, "/api/t/ok")
    assert call["user_id"] == "u-123"
    assert call["result"] == "success"
    assert call["details"]["error"] is None


def test_a_spoofed_identity_header_is_ignored(monkeypatch):
    call = _post(monkeypatch, "/api/t/ok", headers=_SPOOF)
    assert call["user_id"] == "u-123"
    anon = _post(monkeypatch, "/api/t/anon", headers=_SPOOF)
    assert anon["user_id"] == "anonymous"


def test_the_decorator_helper_ignores_identity_headers_too():
    request = _request_with(None, headers=_SPOOF)
    assert audit_middleware._extract_user(request) == "anonymous"


def test_an_unauthenticated_401_is_anonymous_with_a_reason_and_the_credential_kind(monkeypatch):
    call = _post(monkeypatch, "/api/t/anon", headers={"Authorization": "Bearer secret-token-value"})
    assert call["user_id"] == "anonymous"
    assert call["result"] == "denied"
    assert call["details"]["error"] == "authentication_required"
    assert call["details"]["credential_kind"] == "bearer"
    assert "secret-token-value" not in repr(call)


def test_a_returned_403_and_504_record_a_reason_and_keep_the_actor(monkeypatch):
    forbidden = _post(monkeypatch, "/api/t/forbidden")
    assert (forbidden["user_id"], forbidden["result"], forbidden["details"]["error"]) == (
        "u-123",
        "denied",
        "forbidden",
    )
    timeout = _post(monkeypatch, "/api/t/timeout")
    assert (timeout["user_id"], timeout["result"], timeout["details"]["error"]) == (
        "u-123",
        "failed",
        "gateway_timeout",
    )


def test_a_raised_error_records_its_class_not_its_text(monkeypatch):
    call = _post(monkeypatch, "/api/t/crash")
    assert call["result"] == "error"
    assert call["details"]["error"] == "RuntimeError"
    assert "abc123" not in repr(call)


def test_get_current_user_records_the_principal_it_resolved(monkeypatch):
    async def _admitted(request):
        return HUMAN_PRINCIPAL

    monkeypatch.setattr(auth_middleware, "admit_opted_in_service", _admitted)
    request = SimpleNamespace(state=SimpleNamespace(), headers={})
    assert asyncio.run(auth_middleware.get_current_user(request)) == HUMAN_PRINCIPAL
    assert audit_middleware._extract_user(request) == "u-123"


def _device_request(monkeypatch, principal):
    stub = SimpleNamespace(_extract_user_from_device_jwt=_async_value(principal))
    monkeypatch.setattr(auth_middleware, "get_auth_middleware", lambda: stub)
    return SimpleNamespace(state=SimpleNamespace(), headers={})


def _async_value(value):
    async def _value(*_args, **_kwargs):
        return value

    return _value


def test_a_device_jwt_is_attributed_to_the_device_not_its_owner_or_anonymous(monkeypatch):
    device = {
        "username": "device:d-9",
        "user_id": "u-123",
        "role": "device",
        "scope": "read",
        "auth_method": "device_jwt",
    }
    request = _device_request(monkeypatch, device)
    assert asyncio.run(auth_middleware.require_device_jwt()(request)) == device
    assert audit_middleware._extract_user(request) == "device:d-9"


def test_an_opted_in_service_key_is_attributed_to_the_service_not_anonymous(monkeypatch):
    request = SimpleNamespace(state=SimpleNamespace(), headers={}, scope={})

    async def _admit(req, caller):
        return SERVICE_PRINCIPAL

    monkeypatch.setattr(auth_service_opt_in, "opted_in_caller", lambda req: "ci-runner")
    monkeypatch.setattr(auth_service_opt_in, "_key_presented", lambda req: True)
    monkeypatch.setattr(auth_service_opt_in, "admit_service", _admit)
    assert asyncio.run(auth_service_opt_in.admit_opted_in_service(request)) == SERVICE_PRINCIPAL
    assert audit_middleware._extract_user(request) == "service:ci-runner"


def test_a_run_jwt_is_attributed_to_the_run():
    run = {"username": "run:r-1", "role": "run_jwt", "auth_method": "run_jwt"}
    assert audit_middleware._extract_user(_request_with(run)) == "run:r-1"


def test_a_human_resolved_directly_by_the_auth_middleware_is_the_actor():
    stub = SimpleNamespace(enable_auth=False, _get_auth_disabled_user=lambda: HUMAN_PRINCIPAL)
    request = SimpleNamespace(state=SimpleNamespace(), headers={})
    assert _AM.get_user_from_request(stub, request) == HUMAN_PRINCIPAL
    assert audit_middleware._extract_user(request) == "u-123"


def _revoked_app(monkeypatch, failure: BaseException | None = None) -> FastAPI:
    import auth_revocation

    async def _revoked(_claims):
        raise failure or HTTPException(status_code=401, detail="Token revoked")

    monkeypatch.setattr(auth_revocation, "reject_if_revoked_by_password_change", _revoked)
    user = {**HUMAN_PRINCIPAL, "auth_method": "jwt", "iat": 1}
    stub = SimpleNamespace(enable_auth=False, _get_auth_disabled_user=lambda: user)
    stub.get_user_from_request = lambda request: _AM.get_user_from_request(stub, request)
    app = FastAPI()
    app.add_middleware(audit_middleware.AuditMiddleware)

    @app.post("/api/t/revoked")
    async def revoked_route(request: Request):
        await auth_revocation.resolve_human_user_via(stub, request)

    return app


def test_a_revoked_pre_password_change_token_is_anonymous_not_the_user(monkeypatch):
    """The principal is recorded only once the password-epoch gate passes (#22622)."""
    monkeypatch.setattr(sys.modules[__name__], "_app", lambda: _revoked_app(monkeypatch))
    call = _post(monkeypatch, "/api/t/revoked")
    assert call["user_id"] == "anonymous"
    assert call["details"]["error"] == "authentication_required"


def test_a_gate_that_fails_with_any_error_still_leaves_the_actor_anonymous(monkeypatch):
    """An injected epoch store can raise anything, and a disconnect is a BaseException: restore on all (#22622)."""
    monkeypatch.setattr(sys.modules[__name__], "_app", lambda: _revoked_app(monkeypatch, RuntimeError("store down")))
    call = _post(monkeypatch, "/api/t/revoked")
    assert call["user_id"] == "anonymous"


def test_a_cancelled_gate_restores_the_recorded_principal(monkeypatch):
    import auth_revocation

    async def _cancelled(_claims):
        raise asyncio.CancelledError

    monkeypatch.setattr(auth_revocation, "reject_if_revoked_by_password_change", _cancelled)
    user = {**HUMAN_PRINCIPAL, "auth_method": "jwt", "iat": 1}
    stub = SimpleNamespace(enable_auth=False, _get_auth_disabled_user=lambda: user)
    stub.get_user_from_request = lambda request: _AM.get_user_from_request(stub, request)
    request = SimpleNamespace(state=SimpleNamespace(), headers={})
    try:
        asyncio.run(auth_revocation.resolve_human_user_via(stub, request))
    except asyncio.CancelledError:
        pass
    assert audit_middleware._extract_user(request) == "anonymous"
