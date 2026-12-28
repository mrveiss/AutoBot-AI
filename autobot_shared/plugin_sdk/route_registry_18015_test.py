# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a package may declare as an HTTP route, and how its handler is run and ended (#18015)."""

import asyncio
import json
import sys

import pytest
from pydantic import ValidationError

from autobot_shared.plugin_attribution import current_plugin
from autobot_shared.plugin_sdk import capability_use, route_registry
from autobot_shared.plugin_sdk.base import BasePlugin, PluginManifest, PluginRegistry, PluginStatus
from autobot_shared.plugin_sdk.capabilities import CapabilityChecker, CapabilityError, PluginCapability
from autobot_shared.plugin_sdk.loader import PluginLoader
from autobot_shared.plugin_sdk.new_package import create_package
from autobot_shared.plugin_sdk.package_check import check_package
from autobot_shared.plugin_sdk.point_catalog import CONTRACTS, HTTP_ROUTES
from autobot_shared.plugin_sdk.route_contract import PackageRequest, PackageRoute
from autobot_shared.plugin_sdk.route_registry import RouteBusy, RouteGone, RouteRegistry, RouteTimeout

_NAME = "route_pkg"


class _Plugin(BasePlugin):
    async def initialize(self) -> None:
        self.ended = []

    async def shutdown(self) -> None:
        self.ended.append("shutdown")


class _Redis:
    async def xadd(self, stream, entry, maxlen=None) -> None:
        return None


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    async def client(database="main"):
        return _Redis()

    monkeypatch.setattr(capability_use, "get_async_redis_client", client)
    CapabilityChecker().clear()
    RouteRegistry().clear()
    yield
    PluginRegistry().unregister(_NAME)
    RouteRegistry().clear()
    CapabilityChecker().clear()


def _manifest(*routes: dict, capabilities=("network:inbound",)) -> PluginManifest:
    return PluginManifest(
        name=_NAME,
        version="1.0.0",
        display_name=_NAME,
        description="planted",
        author="mrveiss",
        entry_point=f"{_NAME}.main",
        capabilities=list(capabilities),
        routes=list(routes),
    )


def _loaded(*routes: dict, granted: bool = True) -> _Plugin:
    manifest = _manifest(*routes)
    asyncio.run(CapabilityChecker().admit(_NAME, manifest.capabilities if granted else [], trusted=True))
    plugin = _Plugin(manifest)
    plugin.ended = []
    PluginRegistry().register(plugin)
    return plugin


_GET = {"method": "GET", "path": "/items/{item}", "access": "user"}


async def _handler(request):
    return {"package": current_plugin()}


def _request() -> PackageRequest:
    return PackageRequest("GET", {"item": "1"}, {}, None, "u", "user")


def _served(*handlers) -> list:
    """A running package whose routes ``/h0``, ``/h1``, ... are filled with *handlers*; their entries."""
    plugin = _loaded(*({"method": "GET", "path": f"/h{i}"} for i in range(len(handlers))))
    plugin.status = PluginStatus.ENABLED
    for i, handler in enumerate(handlers):
        RouteRegistry().register("GET", f"/h{i}", handler, _NAME)
    return [RouteRegistry().find(_NAME, "GET", [f"h{i}"])[0] for i in range(len(handlers))]


def test_access_left_out_is_admin_and_there_is_no_value_for_anyone() -> None:
    assert PackageRoute(method="GET", path="/a").access == "admin"
    assert PackageRoute(method="GET", path="/a", access="knowledge.read").access == "knowledge.read"
    for refused in ("public", "anonymous", "", "no.such.permission"):
        with pytest.raises(ValidationError):
            PackageRoute(method="GET", path="/a", access=refused)
    with pytest.raises(ValidationError):
        PackageRoute(method="GET", path="/a", auth=False)


@pytest.mark.parametrize(
    "path",
    ["", "a", "/", "/a/", "//a", "/a/..", "/./a", "/a%2Fb", "/a\\b", "/a/{x}/{x}", "/a{x}", "/{X}", "/.hidden"],
)
def test_a_path_that_is_not_plain_segments_is_refused(path) -> None:
    with pytest.raises(ValidationError):
        PackageRoute(method="GET", path=path)


def test_two_routes_that_match_one_path_are_refused() -> None:
    with pytest.raises(ValidationError):
        _manifest({"method": "GET", "path": "/a/{x}"}, {"method": "GET", "path": "/a/b"})
    assert _manifest({"method": "GET", "path": "/a/{x}"}, {"method": "POST", "path": "/a/b"}).routes


def test_only_a_declared_route_is_registered_and_it_runs_as_its_package() -> None:
    _loaded(_GET).status = PluginStatus.ENABLED

    with pytest.raises(ValueError):
        RouteRegistry().register("GET", "/other", _handler, _NAME)
    with pytest.raises(ValueError):
        RouteRegistry().register("GET", "/items/{item}", lambda request: {}, _NAME)
    RouteRegistry().register("GET", "/items/{item}", _handler, _NAME)

    entry, parameters = RouteRegistry().find(_NAME, "GET", ["items", "7"])
    assert parameters == {"item": "7"}
    assert asyncio.run(RouteRegistry().call(_NAME, entry, _request())) == (True, {"package": _NAME})
    assert RouteRegistry().find(_NAME, "POST", ["items", "7"]) is None
    assert RouteRegistry().find(_NAME, "GET", ["items"]) is None


def test_a_package_without_network_inbound_registers_and_serves_nothing() -> None:
    _loaded(_GET, granted=False)

    with pytest.raises(CapabilityError):
        RouteRegistry().register("GET", "/items/{item}", _handler, _NAME)

    assert RouteRegistry().routes(_NAME) == []


def test_a_grant_that_is_gone_stops_serving() -> None:
    _loaded(_GET)
    RouteRegistry().register("GET", "/items/{item}", _handler, _NAME)

    CapabilityChecker().revoke_capabilities(_NAME)

    assert RouteRegistry().find(_NAME, "GET", ["items", "7"]) is None
    assert PluginCapability.NETWORK_INBOUND not in CapabilityChecker().get_granted_capabilities(_NAME)


def test_the_cap_and_the_time_limit(monkeypatch) -> None:
    """Protects the cap in ``_start`` and the timeout of the wait in ``call``."""
    monkeypatch.setattr(route_registry, "CONCURRENCY_PER_PACKAGE", 1)
    monkeypatch.setattr(route_registry, "HANDLER_TIMEOUT_S", 0.05)

    async def slow(request):
        await asyncio.sleep(5)

    (entry,) = _served(slow)

    async def scenario():
        first = asyncio.create_task(RouteRegistry().call(_NAME, entry, _request()))
        await asyncio.sleep(0)
        with pytest.raises(RouteBusy):
            await RouteRegistry().call(_NAME, entry, _request())
        with pytest.raises(RouteTimeout):
            await first

    asyncio.run(scenario())


def test_a_slot_is_free_again_after_success_error_and_timeout(monkeypatch) -> None:
    """Protects ``task.add_done_callback(running.discard)`` and the ``task.cancel()`` in ``call``."""
    monkeypatch.setattr(route_registry, "CONCURRENCY_PER_PACKAGE", 1)
    monkeypatch.setattr(route_registry, "HANDLER_TIMEOUT_S", 0.05)

    async def fine(request):
        return 1

    async def broken(request):
        raise RuntimeError("no")

    async def slow(request):
        await asyncio.sleep(5)

    ok, bad, late = _served(fine, broken, slow)

    async def scenario():
        for entry in (ok, bad):
            await RouteRegistry().call(_NAME, entry, _request())
            await asyncio.sleep(0)
            assert await RouteRegistry().call(_NAME, ok, _request()) == (True, 1)
        with pytest.raises(RouteTimeout):
            await RouteRegistry().call(_NAME, late, _request())
        await asyncio.sleep(0.01)
        assert await RouteRegistry().call(_NAME, ok, _request()) == (True, 1)

    asyncio.run(scenario())


def test_what_a_handler_raises_comes_back_as_a_value() -> None:
    async def broken(request):
        raise SystemExit("never out of the task")

    (entry,) = _served(broken)

    ok, error = asyncio.run(RouteRegistry().call(_NAME, entry, _request()))

    assert ok is False and isinstance(error, SystemExit)


def test_a_handlers_own_cancel_is_its_failure_and_the_callers_cancel_goes_on() -> None:
    """Protects the ``_holds`` test after ``task.cancelled()``, and that ``call`` catches no cancel."""

    async def gives_up(request):
        raise asyncio.CancelledError

    async def slow(request):
        await asyncio.sleep(5)

    own, late = _served(gives_up, slow)

    async def scenario():
        ok, error = await RouteRegistry().call(_NAME, own, _request())
        assert ok is False and isinstance(error, asyncio.CancelledError)
        call = asyncio.create_task(RouteRegistry().call(_NAME, late, _request()))
        await asyncio.sleep(0)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call

    asyncio.run(scenario())


@pytest.mark.parametrize("ended_by", ["unload", "disable", "reload", "closing"])
def test_a_request_admitted_before_the_package_ended_does_not_run(ended_by) -> None:
    """Protects the ``_holds`` and ``is_package_running`` check in ``_start``."""
    ran = []

    async def handler(request):
        ran.append(True)

    (entry,) = _served(handler)

    async def scenario():
        if ended_by == "unload":
            await PluginLoader(plugin_dirs=[]).unload_plugin(_NAME)
        elif ended_by == "disable":
            PluginRegistry().get_plugin(_NAME).status = PluginStatus.DISABLED
        elif ended_by == "reload":
            RouteRegistry().unregister_plugin(_NAME)
            RouteRegistry().register("GET", "/h0", handler, _NAME)
        else:
            await RouteRegistry().drain(_NAME)
        with pytest.raises(RouteGone):
            await RouteRegistry().call(_NAME, entry, _request())

    asyncio.run(scenario())
    assert ran == []


def test_drain_refuses_new_calls_waits_and_then_cancels(monkeypatch) -> None:
    monkeypatch.setattr(route_registry, "DRAIN_TIMEOUT_S", 0.1)
    done = []

    async def quick(request):
        await asyncio.sleep(0.01)
        done.append("quick")

    async def stuck(request):
        await asyncio.sleep(5)

    entries = _served(quick, stuck)

    async def scenario():
        calls = [asyncio.create_task(RouteRegistry().call(_NAME, e, _request())) for e in entries]
        await asyncio.sleep(0)
        draining = asyncio.create_task(RouteRegistry().drain(_NAME))
        await asyncio.sleep(0)
        with pytest.raises(RouteGone):
            await RouteRegistry().call(_NAME, entries[0], _request())
        await draining
        assert await calls[0] == (True, None)
        with pytest.raises(RouteGone):
            await calls[1]

    asyncio.run(scenario())
    assert done == ["quick"]


def test_unload_drains_before_shutdown_and_removes_the_routes(monkeypatch) -> None:
    plugin = _loaded(_GET)
    RouteRegistry().register("GET", "/items/{item}", _handler, _NAME)

    async def drain(self, name):
        plugin.ended.append("drain")

    monkeypatch.setattr(RouteRegistry, "drain", drain)

    assert asyncio.run(PluginLoader(plugin_dirs=[]).unload_plugin(_NAME)) is True

    assert plugin.ended == ["drain", "shutdown"]
    assert RouteRegistry().routes(_NAME) == []


def test_the_connection_point_contract() -> None:
    check = CONTRACTS[HTTP_ROUTES].check

    assert check(("GET", "/a/{x}", _handler)) is None
    for refused in (("TRACE", "/a", _handler), ("GET", "/a/..", _handler), ("GET", "/a", len), object()):
        assert check(refused) is not None


@pytest.fixture
def _forget_created_packages():
    """Loading the created package leaves stand-ins in ``sys.modules``; take them out again."""
    before = set(sys.modules)
    yield
    for name in [n for n in set(sys.modules) - before if n.startswith("kit_")]:
        del sys.modules[name]


def test_the_package_check_names_a_declared_route_without_a_handler(tmp_path, _forget_created_packages) -> None:
    """Protects ``_route_problems`` and its use in ``check_package``."""
    package = create_package("module", "kit_route_18015", tmp_path)
    path = package / "plugin.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["capabilities"] = [*manifest.get("capabilities", []), "network:inbound"]
    manifest["routes"] = [{"method": "GET", "path": "/unfilled"}]
    path.write_text(json.dumps(manifest), encoding="utf-8")

    problems = asyncio.run(check_package(package))

    assert "declares GET /unfilled and registers no handler" in problems
