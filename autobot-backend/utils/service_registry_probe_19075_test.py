# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Each service is checked in the protocol it speaks, at the address it is served on (#19075, #23691)."""

import asyncio
import json
import logging
import ssl
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared.service_registry_core import DeploymentMode
from autobot_shared.ssot_config import config as ssot_config
from autobot_shared.status_enums import HealthStatus
from services import service_health_probe
from utils import service_registry
from utils.service_registry import ServiceConfig, ServiceRegistry

_THRESHOLD = 3


class _Http:
    """The shared HTTP client: answers *status*, or raises it, and keeps what it was asked."""

    def __init__(self, status) -> None:
        self.status = status
        self.asked: list = []

    @asynccontextmanager
    async def tracked_request(self, method: str, url: str, **options):
        self.asked.append((method, url, options))
        if isinstance(self.status, Exception):
            raise self.status
        yield SimpleNamespace(status=self.status)


def _registry(*services: ServiceConfig) -> ServiceRegistry:
    """A registry of *services* only, with limits that no configuration file decides."""
    registry = ServiceRegistry.__new__(ServiceRegistry)
    registry.logger = logging.getLogger("registry-under-test")
    registry.services, registry.health_status = {}, {}
    for service in services:
        service.timeout, service.retries = 5, 1
        service.circuit_breaker_threshold, service.circuit_breaker_timeout = _THRESHOLD, 30
        registry.register_service(service)
    return registry


def _web(**fields) -> ServiceConfig:
    return ServiceConfig(**{"name": "web", "host": "web.example", "port": 80, "health_endpoint": "/health", **fields})


def _check(registry: ServiceRegistry, name: str, *, http=None, redis=None):
    """One check; an HTTP call without *http*, or a Redis one without *redis*, fails the test."""
    http_client = patch.object(service_registry, "get_http_client", return_value=http or MagicMock(spec=[]))
    get_redis = AsyncMock(side_effect=redis if isinstance(redis, Exception) else None, return_value=redis)
    with http_client, patch("autobot_shared.redis_client.get_redis_client", new=get_redis):
        health = asyncio.run(registry.check_service_health(name))
    if redis is None:
        get_redis.assert_not_awaited()
    else:
        get_redis.assert_awaited_once_with(async_client=True, database="main")
    return health


@pytest.fixture(autouse=True)
def endpoint(monkeypatch) -> SimpleNamespace:
    """The Redis the canonical client dials, so no setting of the machine decides these tests."""
    resolved = SimpleNamespace(host="redis.example", port=6379, tls=False)
    monkeypatch.setattr("autobot_shared.redis_management.endpoint.resolve_redis_endpoint", lambda *_: resolved)
    return resolved


def _redis(scheme: str = "redis", **fields) -> ServiceConfig:
    where = {"name": "redis", "host": "redis.example", "port": 6379, **fields}
    return ServiceConfig(**where, scheme=scheme, health_endpoint="/")


@pytest.mark.parametrize("scheme", ["redis", "rediss"])
def test_a_redis_that_answers_a_ping_is_healthy(scheme, endpoint) -> None:
    endpoint.tls = scheme == "rediss"
    client = MagicMock(ping=AsyncMock(return_value=True))
    health = _check(_registry(_redis(scheme)), "redis", redis=client)
    assert (health.status, health.error, health.failure_count) == (HealthStatus.HEALTHY, None, 0)
    assert health.response_time >= 0 and health.last_check > 0
    client.ping.assert_awaited_once_with()


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (MagicMock(ping=AsyncMock(side_effect=ConnectionError("redis.example:6379"))), "ConnectionError"),
        (MagicMock(ping=AsyncMock(return_value=False)), "no answer to PING"),
        (ConnectionError("redis.example:6379"), "ConnectionError"),
    ],
)
def test_a_redis_that_does_not_answer_is_unhealthy(answer, error) -> None:
    health = _check(_registry(_redis()), "redis", redis=answer)
    assert (health.status, health.error, health.response_time) == (HealthStatus.UNHEALTHY, error, None)


def test_a_redis_client_that_cannot_be_had_is_unhealthy() -> None:
    get_redis = AsyncMock(return_value=None)
    with patch("autobot_shared.redis_client.get_redis_client", new=get_redis):
        health = asyncio.run(_registry(_redis()).check_service_health("redis"))
    get_redis.assert_awaited_once_with(async_client=True, database="main")
    assert (health.status, health.error) == (HealthStatus.UNHEALTHY, "no connection")


@pytest.mark.parametrize(
    "other", [{"host": "other.example"}, {"port": 6380}, {"scheme": "rediss"}, {"scheme": "amqp"}], ids=str
)
def test_another_redis_is_not_answered_for_by_the_canonical_one(other) -> None:
    assert _check(_registry(_redis(**other)), "redis").status is HealthStatus.UNKNOWN


def test_a_scheme_without_a_check_is_unknown_not_failed() -> None:
    registry = _registry(_web(scheme="amqp"))
    for _ in range(_THRESHOLD + 1):
        health = _check(registry, "web")
    assert (health.status, health.failure_count) == (HealthStatus.UNKNOWN, 0)
    assert "amqp" in health.error


def test_an_http_service_is_asked_at_its_health_url() -> None:
    http = _Http(200)
    health = _check(_registry(_web()), "web", http=http)
    assert (health.status, health.error) == (HealthStatus.HEALTHY, None)
    ((method, url, options),) = http.asked
    assert (method, url, options["suppress_error_log"]) == ("GET", "http://web.example:80/health", True)
    assert "ssl" not in options


def test_an_https_service_is_verified() -> None:
    http = _Http(200)
    with patch.dict("os.environ", {"AUTOBOT_SKIP_TLS_VERIFY": ""}):
        _check(_registry(_web(scheme="https", port=443)), "web", http=http)
    context = http.asked[0][2]["ssl"]
    assert context.verify_mode is ssl.CERT_REQUIRED and context.check_hostname


@pytest.mark.parametrize(("answer", "error"), [(503, "HTTP 503"), (OSError("web.example refused"), "OSError")])
def test_a_failed_check_keeps_its_own_outcome_and_no_time(answer, error) -> None:
    registry = _registry(_web())
    _check(registry, "web", http=_Http(200))
    health = _check(registry, "web", http=_Http(answer))
    assert (health.status, health.error, health.response_time) == (HealthStatus.UNHEALTHY, error, None)


def test_circuit_open_is_only_for_a_check_that_was_skipped() -> None:
    registry, http = _registry(_web()), _Http(503)
    statuses = [_check(registry, "web", http=http).status for _ in range(_THRESHOLD + 1)]
    assert statuses == [HealthStatus.UNHEALTHY] * _THRESHOLD + [HealthStatus.CIRCUIT_OPEN]
    assert len(http.asked) == _THRESHOLD


def test_an_opened_breaker_is_logged_once(caplog) -> None:
    registry, http = _registry(_web()), _Http(503)
    for _ in range(_THRESHOLD + 2):
        registry.health_status["web"].circuit_open_until = 0  # the skip window is over before the next run
        _check(registry, "web", http=http)
    lines = [record.getMessage() for record in caplog.records if record.name == "registry-under-test"]
    assert [line for line in lines if "Circuit breaker" in line] == ["Circuit breaker opened for web"]
    assert lines.count("Health check failed for web: HTTP 503") == _THRESHOLD + 2


def test_two_processes_store_one_failure_count() -> None:
    """Each worker process has its own registry; the stored count goes on from the snapshot (#23691)."""
    first, second, http = _registry(_web()), _registry(_web()), _Http(503)
    stored: dict = {}
    counts = []
    for registry in (first, second, first):
        record = json.loads(service_health_probe._record(_check(registry, "web", http=http), stored))
        counts.append(record["failure_count"])
        stored = record
    assert counts == [1, 2, 3]
    assert (first.health_status["web"].failure_count, second.health_status["web"].failure_count) == (2, 1)


def _frontend(served_by: str, monkeypatch) -> ServiceRegistry:
    """The registry's own frontend entry, for an installation whose frontend is served by *served_by*."""
    served = ssot_config.model_copy(
        update={
            "frontend_served_by": served_by,
            "tls": ssot_config.tls.model_copy(update={"frontend_tls_enabled": True, "frontend_tls_port": 9443}),
            "port": ssot_config.port.model_copy(update={"frontend": 5999}),
        }
    )
    monkeypatch.setattr(service_registry, "ssot_config", served)
    registry = _registry(ServiceConfig(name="frontend", host="fe.example", port=5999, health_endpoint="/"))
    registry._point_frontend_at_its_served_url()
    return registry


@pytest.mark.parametrize(
    ("served_by", "url"), [("nginx", "https://fe.example:9443/"), ("vite", "http://fe.example:5999/")]
)
def test_the_frontend_is_checked_where_it_is_served(served_by, url, monkeypatch) -> None:
    http = _Http(200)
    health = _check(_frontend(served_by, monkeypatch), "frontend", http=http)
    assert health.status is HealthStatus.HEALTHY and [asked[1] for asked in http.asked] == [url]


def test_a_frontend_with_an_unknown_server_is_not_checked(monkeypatch) -> None:
    health = _check(_frontend("apache", monkeypatch), "frontend")
    assert (health.status, health.failure_count) == (HealthStatus.UNKNOWN, 0)
    assert "AUTOBOT_FRONTEND_SERVED_BY" in health.error


def test_no_guessed_address_is_shown_for_a_frontend_with_an_unknown_server(monkeypatch) -> None:
    registry = _frontend("apache", monkeypatch)
    registry.deployment_mode, registry.domain = DeploymentMode.LOCAL, ""
    assert registry.get_deployment_info()["services"]["frontend"]["url"] is None


def test_a_service_named_only_in_a_config_file_can_be_checked(tmp_path) -> None:
    """It had no health record and no limits, so its check raised."""
    path = tmp_path / "services.yaml"
    path.write_text("services:\n  extra:\n    host: extra.example\n    port: 81\n", encoding="utf-8")
    registry, http = ServiceRegistry(str(path)), _Http(200)
    assert _check(registry, "extra", http=http).status is HealthStatus.HEALTHY
    assert registry.services["extra"].circuit_breaker_threshold >= 1
