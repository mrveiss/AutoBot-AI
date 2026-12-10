# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""TestClient behaviour tests for the ``api.service_monitor`` routes (#22754).

Replaces the ``inspect.getsource`` assertions of ``TestBatch91ServiceMonitorMigrations``,
``TestBatch92ServiceMonitorMigrations`` and ``TestBatch93ServiceMonitorMigrations``. Those classes asserted on ten
handlers (``get_service_status``, ``ping``, ``get_all_services``, ``get_single_vm_status``, ``debug_vm_config`` ...)
that no longer exist: the module now serves exactly ``GET /services`` and ``GET /vms/status``, so those two are what
is covered. A failing probe is a fixed 500 envelope (``SERVICE_MONITOR`` prefix, category ``server_error``) that never
carries its cause, an offline dependency is reported as ``offline`` with a reason and never fails the route, and a
success answers with the shape its response model promises. Config, Redis and the pooled HTTP client are doubles, so no
test dials a host.

Not asserted: the ``health`` text of a service whose probe raised an unexpected exception. ``_check_http_health``
returns ``str(exc)`` for it, which puts an arbitrary exception message on an unauthenticated route (reported on the PR).
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import aiohttp
import pytest

from api import service_monitor as monitor_api
from autobot_shared import redis_client as redis_module
from autobot_shared.chromadb_endpoints import CHROMADB_HEARTBEAT_PATH
from autobot_shared.http_egress_guard import EGRESS_POLICY
from autobot_shared.ollama_urls import ollama_version_url
from autobot_shared.ssot_config import config as _ssot
from tests._behaviour_app import LEAK, assert_error_envelope, behaviour_client, build_app

_error = partial(assert_error_envelope, prefix="SERVICE_MONITOR")
BASE = "/api/service-monitor"
_PORT = _ssot.port  # the SSOT ports: the hosts below are fake, the ports are never literals
_OLLAMA = f"http://ollama.test:{_PORT.ollama}"
# The ``probes`` fixture replaces the module's probes; the probe tests below need the real ones.
_REAL_HTTP_CHECK = monitor_api._check_http_health
_REAL_REDIS_CHECK = monitor_api._check_redis_health
_URLS = {
    "npu": f"http://npu.test:{_PORT.npu}/health",
    "browser": f"http://browser.test:{_PORT.browser}/health",
    "chromadb": f"http://chroma.test:{_PORT.chromadb}{CHROMADB_HEARTBEAT_PATH}",
    "ollama": ollama_version_url(_OLLAMA),
}


@pytest.fixture
def probes(monkeypatch):
    """Config and both probes replaced; ``probes.http`` answers online unless ``probes.offline`` names the URL."""
    config = SimpleNamespace(
        vm=SimpleNamespace(npu="npu.test", browser="browser.test", chromadb="chroma.test"),
        port=_PORT,
        ollama_url=_OLLAMA,
    )
    offline: dict[str, str] = {}

    async def http(url):
        return ("offline", offline[url]) if url in offline else ("online", "Healthy")

    redis = AsyncMock(return_value=("online", "Connected"))
    ns = SimpleNamespace(offline=offline, http=Mock(side_effect=http), redis=redis)
    monkeypatch.setattr(monitor_api, "_ssot", config)
    monkeypatch.setattr(monitor_api, "_check_http_health", ns.http)
    monkeypatch.setattr(monitor_api, "_check_redis_health", ns.redis)
    return ns


@pytest.fixture
def client(probes):
    return behaviour_client(build_app(monitor_api.router, BASE))


def test_the_services_route_reports_every_service_from_its_probe(client, probes) -> None:
    probes.offline[_URLS["ollama"]] = "Timeout"
    probes.redis.return_value = ("offline", "Unreachable")

    response = client.get(f"{BASE}/services")

    assert (response.status_code, response.json()) == (
        200,
        {
            "services": {
                "backend": {"status": "online", "health": "Running"},
                "redis": {"status": "offline", "health": "Unreachable"},
                "npu_worker": {"status": "online", "health": "Healthy"},
                "ollama": {"status": "offline", "health": "Timeout"},
                "browser": {"status": "online", "health": "Healthy"},
                "chromadb": {"status": "online", "health": "Healthy"},
            }
        },
    )
    assert {call.args[0] for call in probes.http.call_args_list} == set(_URLS.values())


def test_the_vms_route_lists_the_vms_in_order_with_the_probe_message(client, probes) -> None:
    probes.offline[_URLS["browser"]] = "HTTP 503"

    response = client.get(f"{BASE}/vms/status")

    assert (response.status_code, response.json()) == (
        200,
        {
            "vms": [
                {"name": "Backend API", "status": "online", "message": "Running"},
                {"name": "Redis", "status": "online", "message": "Connected"},
                {"name": "NPU Worker", "status": "online", "message": "Healthy"},
                {"name": "Browser Service", "status": "offline", "message": "HTTP 503"},
                {"name": "AI Stack (ChromaDB)", "status": "online", "message": "Healthy"},
            ]
        },
    )
    probed = {call.args[0] for call in probes.http.call_args_list}
    assert probed == {_URLS[k] for k in ("npu", "browser", "chromadb")}


_ROUTES = [("/services", "get_service_statuses"), ("/vms/status", "get_vm_statuses")]


@pytest.mark.parametrize(("route", "operation"), _ROUTES)
@pytest.mark.parametrize("failing", ["redis", "http"])
def test_a_failing_probe_is_a_fixed_500_envelope_that_never_leaks(client, probes, route, operation, failing) -> None:
    if failing == "redis":
        probes.redis.side_effect = RuntimeError(LEAK)
    else:

        async def refuse(url):
            raise RuntimeError(LEAK)

        probes.http.side_effect = refuse

    response = client.get(f"{BASE}{route}")

    assert _error(response, 500, "server_error", operation) == {"operation": operation}


_CONN_KEY = SimpleNamespace(ssl=None, host="h", port=1)


def _http_client(monkeypatch, outcome) -> Mock:
    """Make the pooled client's ``tracked_request`` yield a response with status *outcome*, or raise it."""

    @asynccontextmanager
    async def tracked(*args, **kwargs):
        if isinstance(outcome, BaseException):
            raise outcome
        yield SimpleNamespace(status=outcome)

    request = Mock(side_effect=tracked)
    monkeypatch.setattr(monitor_api, "get_http_client", lambda: SimpleNamespace(tracked_request=request))
    return request


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [
        (200, ("online", "Healthy")),
        (299, ("online", "Healthy")),
        (301, ("offline", "HTTP 301")),
        (503, ("offline", "HTTP 503")),
        (asyncio.TimeoutError(), ("offline", "Timeout")),
        (aiohttp.ClientConnectorError(_CONN_KEY, OSError()), ("offline", "Connection refused")),
    ],
    ids=["200", "299", "301", "503", "timeout", "refused"],
)
def test_an_http_probe_maps_the_response_or_failure_to_a_status_and_reason(monkeypatch, outcome, expected) -> None:
    request = _http_client(monkeypatch, outcome)

    assert asyncio.run(_REAL_HTTP_CHECK("http://svc.test/health")) == expected
    (call,) = request.call_args_list
    assert call.args == ("GET", "http://svc.test/health")
    assert (call.kwargs["guard_egress"], call.kwargs["ssl"]) == (EGRESS_POLICY, False)
    assert call.kwargs["suppress_error_log"] is True


def test_the_redis_probe_reports_connected_or_a_fixed_unreachable_without_the_cause(monkeypatch) -> None:
    client = SimpleNamespace(ping=Mock())
    get_client = Mock(return_value=client)
    monkeypatch.setattr(redis_module, "get_redis_client", get_client)

    online = asyncio.run(_REAL_REDIS_CHECK())
    client.ping.side_effect = ConnectionError(LEAK)
    offline = asyncio.run(_REAL_REDIS_CHECK())

    assert (online, offline) == (("online", "Connected"), ("offline", "Unreachable"))
    get_client.assert_called_with(async_client=False, database="main")
