# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``/api/packages/{name}/{path}``: the base signs in, limits and answers; the package gets data (#18015)."""

import asyncio
import logging
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import auth_middleware
import package_routes
import plugin_enable_state
import plugin_manager
from autobot_shared.plugin_sdk import capability_use
from autobot_shared.plugin_sdk.base import BasePlugin, PluginManifest, PluginRegistry, PluginStatus
from autobot_shared.plugin_sdk.capabilities import CapabilityChecker
from autobot_shared.plugin_sdk.lifecycle import enable_attributed
from autobot_shared.plugin_sdk.loader import PluginLoader
from autobot_shared.plugin_sdk.route_registry import RouteBusy, RouteGone, RouteRegistry, RouteTimeout
from initialization.router_registry.core_router_auth_guard_test import _router_is_gated
from middleware.validation_middleware import MAX_BODY_BYTES, ValidationMiddleware
from testkit.canonical_gate import no_user_middleware, real_admin_gate
from tests.conftest import load_real_auth_middleware

_NAME = "route_host"
_ROUTES = [
    {"method": "GET", "path": "/open", "access": "user"},
    {"method": "POST", "path": "/echo/{key}", "access": "user"},
    {"method": "GET", "path": "/strict"},
    {"method": "GET", "path": "/granted", "access": "api.admin"},
    {"method": "GET", "path": "/held", "access": "knowledge.read"},
    {"method": "GET", "path": "/gives-up", "access": "user"},
    {"method": "GET", "path": "/broken", "access": "user"},
]
_USER = {"username": "u", "role": "user", "user_id": "1"}


class _Plugin(BasePlugin):
    async def initialize(self) -> None:
        return None

    async def shutdown(self) -> None:
        return None


class _Redis:
    async def xadd(self, stream, entry, maxlen=None) -> None:
        return None


async def _ok(request):
    return {"ok": True}


async def _echo(request):
    return {
        "key": request.path_params["key"],
        "query": dict(request.query),
        "body": request.body,
        "user": [request.user_id, request.role],
        "fields": sorted(vars(request)),
    }


async def _broken(request):
    raise RuntimeError("secret-detail-18015")


async def _gives_up(request):
    raise asyncio.CancelledError


@pytest.fixture(autouse=True)
def _package(monkeypatch):
    async def client(database="main"):
        return _Redis()

    monkeypatch.setattr(capability_use, "get_async_redis_client", client)
    monkeypatch.setattr(package_routes, "_limiter", type("L", (), {"acquire_window": AsyncMock(return_value=True)})())
    CapabilityChecker().clear()
    manifest = PluginManifest(
        name=_NAME,
        version="1.0.0",
        display_name=_NAME,
        description="planted",
        author="mrveiss",
        entry_point=f"{_NAME}.main",
        capabilities=["network:inbound"],
        routes=_ROUTES,
    )
    asyncio.run(CapabilityChecker().admit(_NAME, manifest.capabilities, trusted=True))
    plugin = _Plugin(manifest)
    PluginRegistry().register(plugin)
    plugin.status = PluginStatus.ENABLED
    handlers = {"/open": _ok, "/echo/{key}": _echo, "/strict": _ok, "/granted": _ok, "/broken": _broken}
    handlers |= {"/held": _ok, "/gives-up": _gives_up}
    for route in manifest.routes:
        RouteRegistry().register(route.method, route.path, handlers[route.path], _NAME)
    yield plugin
    RouteRegistry().clear()
    PluginRegistry().unregister(_NAME)
    CapabilityChecker().clear()


def _app() -> FastAPI:
    app = FastAPI()
    app.include_router(package_routes.router, prefix="/api")
    return app


def _client(monkeypatch, user: dict, app: FastAPI | None = None) -> TestClient:
    """A client signed in as *user*. ``auth_middleware`` is the stub here, which admits everyone as an admin,

    so the admin check the dispatcher calls is replaced by the real one, which sees *user*.
    """
    app = app or _app()
    app.dependency_overrides[auth_middleware.get_current_user] = lambda: user
    real = load_real_auth_middleware()
    monkeypatch.setattr(real, "resolve_human_user", AsyncMock(return_value=user))
    monkeypatch.setattr(package_routes, "check_admin_permission", real.check_admin_permission)
    return TestClient(app)


def _url(path: str, name: str = _NAME) -> str:
    return f"/api/packages/{name}/{path}"


@pytest.mark.parametrize("path", ["open", "strict", "nothing"])
def test_anonymous_is_401_whatever_it_asks_for(path) -> None:
    with real_admin_gate(no_user_middleware(), gates=("get_current_user",)) as wire:
        assert wire(TestClient(_app())).get(_url(path)).status_code == 401


@pytest.mark.parametrize(
    "role, expected",
    [
        ("user", {"open": 200, "strict": 403, "granted": 403, "held": 200}),
        ("admin", {"open": 200, "strict": 200, "granted": 200, "held": 200}),
    ],
)
def test_access_is_applied_by_the_base(monkeypatch, role, expected) -> None:
    """A user holds ``knowledge.read``: the ``held`` route protects the permission branch of ``_admit``."""
    client = _client(monkeypatch, {**_USER, "role": role})

    answers = {path: client.get(_url(path)) for path in expected}

    assert {path: answer.status_code for path, answer in answers.items()} == expected
    assert all(a.json() == {"detail": "Not permitted"} for a in answers.values() if a.status_code == 403)


def test_the_handler_is_given_data_and_no_header_or_token(monkeypatch) -> None:
    client = _client(monkeypatch, _USER)

    answer = client.post(_url("echo/k1?q=2"), json={"a": 1}, headers={"Authorization": "Bearer t"})

    assert answer.json() == {
        "key": "k1",
        "query": {"q": "2"},
        "body": {"a": 1},
        "user": ["1", "user"],
        "fields": ["body", "method", "path_params", "query", "role", "user_id"],
    }


@pytest.mark.parametrize(
    "method, url",
    [
        ("GET", _url("nothing")),
        ("GET", _url("open", "no_such")),
        ("GET", _url("open/")),
        ("POST", _url("echo/a%2Fb")),  # decodes to two segments: no route has that many, with or without the check
        # Each of these decodes to one segment that ``/echo/{key}`` would take: only ``_segments`` refuses them.
        ("POST", _url("echo/a%5Cb")),
        ("POST", _url("echo/%2E%2E")),
        ("POST", _url("echo/a%252Fb")),
    ],
)
def test_what_nothing_serves_is_404(monkeypatch, method, url) -> None:
    answer = _client(monkeypatch, _USER).request(method, url, follow_redirects=False)

    assert (answer.status_code, answer.json()) == (404, {"detail": "Not found"})


def test_a_package_that_is_not_running_is_404(monkeypatch, _package) -> None:
    _package.status = PluginStatus.DISABLED

    assert _client(monkeypatch, _USER).get(_url("open")).status_code == 404


def test_after_unload_it_is_404(monkeypatch) -> None:
    client = _client(monkeypatch, _USER)
    assert client.get(_url("open")).status_code == 200

    asyncio.run(PluginLoader(plugin_dirs=[]).unload_plugin(_NAME))

    assert client.get(_url("open")).status_code == 404


def test_a_failure_answers_a_fixed_text_and_logs_no_exception_text(monkeypatch, caplog) -> None:
    with caplog.at_level(logging.ERROR):
        answer = _client(monkeypatch, _USER).get(_url("broken"))

    assert (answer.status_code, answer.json()) == (500, {"detail": "The package route failed"})
    assert _NAME in caplog.text and "RuntimeError" in caplog.text
    assert "secret-detail-18015" not in caplog.text


def test_the_existing_body_limit_applies(monkeypatch) -> None:
    """Protects the dispatcher being under ``ValidationMiddleware``: the same route takes a small body."""
    app = _app()
    app.add_middleware(ValidationMiddleware)
    client = _client(monkeypatch, _USER, app)

    assert client.post(_url("echo/k"), json={"a": 1}).status_code == 200
    assert client.post(_url("echo/k"), content=b"x" * (MAX_BODY_BYTES + 1)).status_code == 413


def test_the_rate_limit_is_per_user(monkeypatch) -> None:
    package_routes._limiter.acquire_window.return_value = False

    answer = _client(monkeypatch, _USER).get(_url("open"))

    assert answer.status_code == 429
    assert package_routes._limiter.acquire_window.await_args.args == ("1",)


def test_the_schema_does_not_change_with_packages() -> None:
    assert [path for path in _app().openapi().get("paths", {}) if "packages" in path] == []


def test_the_router_auth_guard_sees_the_dispatcher_as_gated() -> None:
    assert _router_is_gated(package_routes.router)


@pytest.mark.parametrize(
    "error, code", [(RouteBusy, 503), (RouteTimeout, 504), (RouteGone, 404)], ids=["busy", "timeout", "gone"]
)
def test_what_the_registry_raises_has_a_fixed_answer(monkeypatch, error, code) -> None:
    """Protects the three ``except`` branches of ``_answer``."""
    monkeypatch.setattr(RouteRegistry, "call", AsyncMock(side_effect=error("x")))

    assert _client(monkeypatch, _USER).get(_url("open")).status_code == code


def test_a_handlers_own_cancel_answers_500(monkeypatch) -> None:
    answer = _client(monkeypatch, _USER).get(_url("gives-up"))

    assert (answer.status_code, answer.json()) == (500, {"detail": "The package route failed"})


def test_a_value_that_cannot_be_written_as_json_answers_500(monkeypatch) -> None:
    """Protects the ``except Exception`` around ``json.dumps``: a lookup error is none of the usual three."""

    class _Odd(dict):
        def items(self):
            raise KeyError("odd")

    monkeypatch.setattr(RouteRegistry, "call", AsyncMock(return_value=(True, _Odd(a=1))))

    assert _client(monkeypatch, _USER).get(_url("open")).status_code == 500


def test_the_dispatcher_reads_recorded_decisions_before_it_looks(monkeypatch, _package) -> None:
    """Protects ``await refresh_plugin_activity()`` and its place before ``find``."""

    async def disable() -> None:
        _package.status = PluginStatus.DISABLED

    monkeypatch.setattr(package_routes, "refresh_plugin_activity", disable)

    assert _client(monkeypatch, _USER).get(_url("open")).status_code == 404


def _unload(monkeypatch, decide: AsyncMock | None, name: str = _NAME) -> dict:
    """``POST /plugins/{name}/unload`` through the real route; *decide* None keeps the real record path."""
    loader = PluginLoader(plugin_dirs=[])
    if decide is not None:
        monkeypatch.setattr(package_routes, "decide_plugin_enabled", decide)
    monkeypatch.setattr(plugin_manager, "get_plugin_loader", lambda: loader)
    monkeypatch.setattr(plugin_manager, "forget_approval", AsyncMock(return_value=True))
    app = FastAPI()
    app.include_router(plugin_manager.router, prefix="/api")
    app.dependency_overrides[auth_middleware.check_admin_permission] = lambda: True
    app.dependency_overrides[auth_middleware.get_current_user] = lambda: _USER
    answer = TestClient(app).post(f"/api/plugins/{name}/unload")
    assert answer.status_code == 200
    return answer.json()


def test_the_unload_route_records_a_package_with_routes_as_disabled(monkeypatch) -> None:
    """Protects the ``disable_before_unload`` call in the unload route and its note."""
    decide = AsyncMock()

    message = _unload(monkeypatch, decide)["message"]

    assert decide.await_args.args[:2] == (_NAME, False)
    assert "now disabled and must be enabled before it can be loaded again" in message


def test_a_disable_that_cannot_be_recorded_does_not_stop_the_unload(monkeypatch, caplog) -> None:
    """Protects the ``except`` of ``disable_before_unload``."""
    with caplog.at_level(logging.ERROR):
        message = _unload(monkeypatch, AsyncMock(side_effect=OSError("secret-store-18015")))["message"]

    assert PluginRegistry().get_plugin(_NAME) is None
    assert "could not be confirmed as disabled; other workers may still serve it" in message
    assert "OSError" in caplog.text and "secret-store-18015" not in caplog.text


def test_unloading_a_package_without_routes_leaves_it_enabled(monkeypatch) -> None:
    """Protects the ``not plugin.manifest.routes`` return of ``disable_before_unload``."""
    manifest = PluginManifest(
        name="plain_host",
        version="1.0.0",
        display_name="plain",
        description="planted",
        author="mrveiss",
        entry_point="plain_host.main",
    )
    PluginRegistry().register(_Plugin(manifest))
    decide = AsyncMock()

    message = _unload(monkeypatch, decide, "plain_host")["message"]

    decide.assert_not_awaited()
    assert "disabled" not in message
    assert PluginRegistry().get_plugin("plain_host") is None


def test_a_record_store_that_hangs_does_not_stop_the_unload_or_keep_the_lock(monkeypatch) -> None:
    """Protects the ``wait_for`` of ``_record_disabled``; the decision goes through the real function."""

    async def hangs(*args, **kwargs):
        await asyncio.sleep(60)

    monkeypatch.setattr(plugin_enable_state, "audit_decision", AsyncMock())
    monkeypatch.setattr(plugin_enable_state.PluginEnableStore, "put", hangs)
    monkeypatch.setattr(package_routes, "PLUGIN_ENABLE_READ_TIMEOUT_S", 0.05)

    message = _unload(monkeypatch, None)["message"]

    assert "could not be confirmed as disabled" in message
    assert PluginRegistry().get_plugin(_NAME) is None
    assert not plugin_enable_state._decision_locks[_NAME].locked()


def test_requests_end_before_the_disable_is_recorded(monkeypatch, _package) -> None:
    """Protects the order in ``disable_before_unload``: drain, then record."""
    seen = []
    drain = RouteRegistry.drain

    async def drained(self, name):
        seen.append("drain")
        await drain(self, name)

    async def decide(*args):
        seen.append(("record", _package.status, RouteRegistry().find(_NAME, "GET", ["open"])))

    monkeypatch.setattr(RouteRegistry, "drain", drained)

    _unload(monkeypatch, AsyncMock(side_effect=decide))

    assert seen == ["drain", ("record", PluginStatus.ENABLED, None), "drain"]


def test_an_unload_that_does_not_follow_leaves_the_package_serving(monkeypatch) -> None:
    """Protects the ``reopen`` of ``disable_before_unload``. No loop around ``find``: it would record a use."""
    monkeypatch.setattr(package_routes, "decide_plugin_enabled", AsyncMock(side_effect=asyncio.CancelledError))

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(package_routes.disable_before_unload(_NAME, _USER, None))

    assert RouteRegistry().find(_NAME, "GET", ["open"]) is not None


@pytest.fixture
def _forget_loaded_packages():
    """Loading from a file leaves ``plugins.*`` stand-ins in ``sys.modules``; take them out again."""
    before = set(sys.modules)
    yield
    for name in [n for n in set(sys.modules) - before if n.split(".")[0] == "plugins"]:
        del sys.modules[name]


def test_hello_plugin_serves_its_route(monkeypatch, _forget_loaded_packages) -> None:
    root = Path(__file__).resolve().parents[1] / "plugins" / "core-plugins"
    loader = PluginLoader(plugin_dirs=[root], trusted_roots=[root])

    async def load() -> None:
        manifest = next(m for m in loader.discover_plugins() if m.name == "hello-plugin")
        await enable_attributed(await loader.load_plugin(manifest))

    asyncio.run(load())
    try:
        answer = _client(monkeypatch, _USER).get(_url("greeting", "hello-plugin"))
    finally:
        asyncio.run(loader.unload_plugin("hello-plugin"))

    assert answer.json() == {"greeting": "Hello from plugin!"}
