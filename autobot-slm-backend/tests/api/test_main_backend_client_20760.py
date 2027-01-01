# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#20760: the SLM's proxies call the main backend through ONE client, and answer the same way."""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

from services import main_backend_client as backend

_API = Path(__file__).resolve().parents[2] / "api"
_PROXIES = ("voice_proxy.py", "personality_proxy.py", "memory_lifecycle_proxy.py")


class _Client:
    def __init__(self, result) -> None:
        self.result, self.calls = result, []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _install(monkeypatch, result, key: str = "k") -> _Client:
    client = _Client(result)
    if key:
        monkeypatch.setenv("AUTOBOT_INTERNAL_API_KEY", key)
    else:
        monkeypatch.delenv("AUTOBOT_INTERNAL_API_KEY", raising=False)
    monkeypatch.setattr(backend, "backend_url", lambda: "https://backend/")
    monkeypatch.setattr(backend.node_proxy, "node_client", lambda **_k: client)
    return client


class _Request:
    method, headers = "POST", {"Content-Type": "application/json"}

    async def body(self) -> bytes:
        return b'{"x": 1}'


@pytest.mark.asyncio
async def test_a_passthrough_returns_the_backends_answer_as_is(monkeypatch) -> None:
    answer = SimpleNamespace(content=b"nope", status_code=401, headers={"content-type": "application/json"})
    client = _install(monkeypatch, answer)
    response = await backend.forward_to_main_backend(_Request(), "voice/speak", "Voice")
    assert (response.status_code, response.body) == (401, b"nope")
    method, url, kwargs = client.calls[0]
    assert (method, url, kwargs["content"]) == ("POST", "https://backend/api/voice/speak", b'{"x": 1}')
    assert kwargs["headers"]["X-Internal-API-Key"] == "k"  # pragma: allowlist secret -- a fixture value


@pytest.mark.asyncio
@pytest.mark.parametrize("service", ["Voice", "Personality"])
async def test_a_missing_key_is_the_same_503_on_every_passthrough(monkeypatch, service: str) -> None:
    client = _install(monkeypatch, None, key="")
    with pytest.raises(HTTPException) as refused:
        await backend.forward_to_main_backend(_Request(), "x", service)
    assert refused.value.status_code == 503
    assert refused.value.detail == f"{service} service not configured (missing internal API key)"
    assert client.calls == [], "nothing is sent without the key"


@pytest.mark.asyncio
async def test_a_transport_failure_is_the_shared_classification(monkeypatch) -> None:
    _install(monkeypatch, httpx.ConnectError("refused"))
    with pytest.raises(backend.MainBackendUnavailable) as unavailable:
        await backend.call_main_backend("GET", "memory/lifecycle")
    assert unavailable.value.reason == backend.node_proxy.REASON_UNREACHABLE


def test_no_proxy_keeps_its_own_copy_of_the_call() -> None:
    """One client: no `_proxy_to_main_backend`, and every proxy reaches the backend through the client."""
    for name in _PROXIES:
        source = (_API / name).read_text(encoding="utf-8")
        defined = {n.name for n in ast.walk(ast.parse(source)) if isinstance(n, ast.AsyncFunctionDef)}
        assert "_proxy_to_main_backend" not in defined, name
        assert "services.main_backend_client" in source, name
        assert "node_proxy.internal_headers" not in source, f"{name} builds its own request again"


@pytest.mark.asyncio
async def test_a_timeout_is_a_504(monkeypatch) -> None:
    _install(monkeypatch, httpx.TimeoutException("slow"))
    with pytest.raises(HTTPException) as refused:
        await backend.forward_to_main_backend(_Request(), "voice/speak", "Voice")
    assert refused.value.status_code == 504


@pytest.mark.asyncio
async def test_an_unset_backend_url_is_a_503_not_configured(monkeypatch) -> None:
    """resolve_node_url returns "" when neither AUTOBOT_BACKEND_URL nor the authority base is set."""
    client = _install(monkeypatch, None)
    monkeypatch.setattr(backend, "backend_url", lambda: "")
    with pytest.raises(HTTPException) as refused:
        await backend.forward_to_main_backend(_Request(), "voice/speak", "Voice")
    assert (refused.value.status_code, refused.value.detail) == (503, "Voice service not configured")
    assert client.calls == []


@pytest.mark.asyncio
async def test_the_personality_root_keeps_its_trailing_slash(monkeypatch) -> None:
    from api import personality_proxy

    answer = SimpleNamespace(content=b"{}", status_code=200, headers={"content-type": "application/json"})
    client = _install(monkeypatch, answer)
    root = next(route.endpoint for route in personality_proxy.router.routes if route.path.endswith("/personality/"))
    await root(request=_Request(), current_user={"admin": True})
    assert client.calls[0][1] == "https://backend/api/personality/"


@pytest.mark.asyncio
async def test_the_memory_proxy_names_a_missing_key_as_config(monkeypatch) -> None:
    from api import memory_lifecycle_proxy

    _install(monkeypatch, None, key="")
    monkeypatch.setattr(memory_lifecycle_proxy, "backend_url", lambda: "https://backend")
    body = await memory_lifecycle_proxy.get_memory_lifecycle(limit=5, _user=None)
    assert body.degraded is True
    assert body.nodes[0].error.value == backend.node_proxy.REASON_KEY_NOT_CONFIGURED


@pytest.mark.asyncio
@pytest.mark.parametrize("status, reported", [(401, True), (403, False), (500, False), (200, False)])
async def test_a_refused_internal_key_is_reported_once_whichever_proxy_met_it(monkeypatch, status, reported) -> None:
    """#20750's finding, in the one client: a 401 on the internal key reports; any other answer doesn't."""
    from unittest.mock import AsyncMock

    report = AsyncMock()
    monkeypatch.setattr(backend, "report_backend_refused_internal_key", report)
    answer = SimpleNamespace(content=b"{}", status_code=status, headers={"content-type": "application/json"})
    _install(monkeypatch, answer)
    response = await backend.forward_to_main_backend(_Request(), "personality/toggle", "Personality")
    assert response.status_code == status, "the backend's answer still goes back unchanged"
    await asyncio.gather(*backend._pending_reports)  # the report runs in the background
    if reported:
        report.assert_awaited_once_with("/api/personality/toggle")
    else:
        report.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failing_report_never_costs_the_caller_its_answer(monkeypatch) -> None:
    """The report runs in the background: a reporter that raises still leaves the 401 returned, and is logged."""

    async def broken(_path):
        raise RuntimeError("db down")

    monkeypatch.setattr(backend, "report_backend_refused_internal_key", broken)
    answer = SimpleNamespace(content=b"{}", status_code=401, headers={"content-type": "application/json"})
    _install(monkeypatch, answer)
    response = await backend.forward_to_main_backend(_Request(), "voice/speak", "Voice")
    assert response.status_code == 401
    await asyncio.gather(*backend._pending_reports, return_exceptions=True)
    assert not backend._pending_reports, "the finished task is released"


def test_the_proxy_endpoints_the_frontend_calls_are_in_the_openapi_schema() -> None:
    """#22613: the hidden multi-method catch-alls left 11 correct calls absent from the generated api.ts."""
    from fastapi import FastAPI

    from api import personality_proxy, voice_proxy

    app = FastAPI()
    app.include_router(personality_proxy.router, prefix="/api")
    app.include_router(voice_proxy.router, prefix="/api")
    schema = app.openapi()
    expected = {
        "/api/personality/profiles": {"get", "post"},
        "/api/personality/profiles/{profile_id}": {"get", "put", "delete"},
        "/api/personality/profiles/{profile_id}/activate": {"post"},
        "/api/personality/profiles/{profile_id}/reset": {"post"},
        "/api/personality/status": {"get"},
        "/api/personality/active": {"get"},
        "/api/personality/toggle": {"post"},
        "/api/voice/voices": {"get"},
    }
    for path, methods in expected.items():
        assert set(schema["paths"][path]) == methods, path
    assert "/api/personality/{path}" not in schema["paths"]  # the catch-all stays hidden (#12420)
    ids = [op["operationId"] for item in schema["paths"].values() for op in item.values()]
    assert len(ids) == len(set(ids)), "duplicate operationIds"


def _explicit_and_catch_all(module):
    """Split a proxy router's routes into the schema-visible explicit ones and its hidden catch-all."""
    routes = list(module.router.routes)
    catch_all = [r for r in routes if r.path.endswith("{path:path}")]
    assert len(catch_all) == 1, "exactly one catch-all"
    return [r for r in routes if r.include_in_schema], routes.index(catch_all[0]), routes


def test_every_explicit_proxy_route_precedes_the_catch_all_and_keeps_its_auth() -> None:
    """#22613: Starlette matches in registration order, and each explicit route must still require a user."""
    from api import personality_proxy, voice_proxy
    from services.auth import get_current_user

    for module in (personality_proxy, voice_proxy):
        explicit, catch_all_at, routes = _explicit_and_catch_all(module)
        assert explicit, module.__name__
        for route in explicit:
            assert routes.index(route) < catch_all_at, f"{route.path} is shadowed by the catch-all"
            calls = [dep.call for dep in route.dependant.dependencies]
            assert get_current_user in calls, f"{route.path} lost its get_current_user dependency"


@pytest.mark.asyncio
async def test_a_non_admin_cannot_reach_the_backend_through_a_mutating_explicit_personality_route(monkeypatch) -> None:
    from api import personality_proxy

    forwarded = []

    async def fake_forward(*args, **_kwargs):
        forwarded.append(args)

    monkeypatch.setattr(personality_proxy, "forward_to_main_backend", fake_forward)
    mutating = [r for r in personality_proxy.router.routes if r.include_in_schema and r.methods - {"GET"}]
    prefix = personality_proxy.router.prefix
    assert prefix == "/personality", "the router prefix changed; update the admin-gated route set"
    expected = {
        ("POST", f"{prefix}/profiles"),
        ("PUT", f"{prefix}/profiles/{{profile_id}}"),
        ("DELETE", f"{prefix}/profiles/{{profile_id}}"),
        ("POST", f"{prefix}/profiles/{{profile_id}}/activate"),
        ("POST", f"{prefix}/profiles/{{profile_id}}/reset"),
        ("POST", f"{prefix}/toggle"),
    }
    found = {(m, r.path) for r in mutating for m in r.methods}
    assert found == expected and len(mutating) == 6, f"expected exactly {sorted(expected)}, found {sorted(found)}"
    for route in mutating:
        kwargs = {"profile_id": "p"} if "{profile_id}" in route.path else {}
        request = _Request()
        request.method = sorted(route.methods)[0]
        with pytest.raises(HTTPException) as refused:
            await route.endpoint(request=request, current_user={"admin": False}, **kwargs)
        assert refused.value.status_code == 403, route.path
    assert forwarded == [], "no non-admin call reached the main backend"


# --- #20750: the backend's internal routes also need a signature -------------------

_INTERNAL_PATH = "internal/slm/stale-file-proposals"


@pytest.mark.asyncio
async def test_a_call_to_an_internal_route_is_signed_and_any_other_is_not(monkeypatch) -> None:
    monkeypatch.setenv("SLM_SERVICE_KEY", "s" * 64)
    client = _install(monkeypatch, SimpleNamespace(status_code=200))
    await backend.call_main_backend("POST", _INTERNAL_PATH)
    await backend.call_main_backend("GET", "memory/lifecycle")
    signed, plain = (kwargs["headers"] for _method, _url, kwargs in client.calls)
    assert {"X-Internal-API-Key", "X-Service-ID", "X-Service-Signature", "X-Service-Timestamp"} <= set(signed)
    assert not [name for name in plain if name.startswith("X-Service-")]


@pytest.mark.asyncio
async def test_without_a_signing_key_an_internal_call_is_refused_and_not_sent(monkeypatch) -> None:
    for name in ("SLM_SERVICE_KEY", "SLM_SECRETS_FILE"):
        monkeypatch.delenv(name, raising=False)
    client = _install(monkeypatch, None)
    with pytest.raises(backend.MainBackendUnavailable) as unavailable:
        await backend.call_main_backend("POST", _INTERNAL_PATH, service="Stale file cleanup")
    assert unavailable.value.status_code == 503
    assert unavailable.value.reason == backend.node_proxy.REASON_SIGNING_KEY_MISSING
    assert client.calls == [], "never sent unsigned"


@pytest.mark.asyncio
@pytest.mark.parametrize("body, reports", [({"authenticated": False}, 0), ({"detail": "x"}, 1)])
async def test_a_refused_signature_is_not_reported_as_a_refused_internal_key(monkeypatch, body, reports) -> None:
    monkeypatch.setenv("SLM_SERVICE_KEY", "s" * 64)
    _install(monkeypatch, SimpleNamespace(status_code=401, json=lambda: body))
    reported = []
    monkeypatch.setattr(backend, "_report_in_background", reported.append)
    await backend.call_main_backend("POST", _INTERNAL_PATH)
    assert reported == [f"/api/{_INTERNAL_PATH}"] * reports


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status, body, reports", [(401, {"detail": "x"}, 1), (401, {"authenticated": False}, 0), (403, {}, 0)]
)
async def test_the_approval_queue_reports_a_refused_internal_key_too(monkeypatch, status, body, reports) -> None:
    """#22653: the same finding, by the same function, and the caller still gets the backend's answer."""
    from unittest.mock import AsyncMock

    from services import slm_approval_client as queue

    answer = SimpleNamespace(status_code=status, json=lambda: body)
    client = _install(monkeypatch, answer)
    client.post = AsyncMock(return_value=answer)
    report = AsyncMock()
    monkeypatch.setenv("SLM_SERVICE_KEY", "s" * 64)
    monkeypatch.setattr(queue.node_proxy, "resolve_node_url", lambda _url: "https://backend.invalid")
    monkeypatch.setattr(queue, "assert_egress_policy", AsyncMock())
    monkeypatch.setattr(backend, "report_backend_refused_internal_key", report)
    assert await queue.post_to_queue(f"/api/{_INTERNAL_PATH}", {}) is answer
    await asyncio.gather(*backend._pending_reports)
    assert [call.args for call in report.await_args_list] == [(f"/api/{_INTERNAL_PATH}",)] * reports
