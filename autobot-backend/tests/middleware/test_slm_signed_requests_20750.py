# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#20750: the headers the SLM sends pass the REAL service-auth enforcement; the same request unsigned does not.

The app is a stand-in with the real middleware and the route's own internal-key check left in place as a second
layer. Only Redis is faked, holding the key as the SLM's ensure step stores it.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from autobot_shared import node_proxy
from autobot_shared.service_signing import service_key_name
from autobot_shared.slm_credential_actions import PROPOSAL_PATH
from middleware import service_auth_enforcement as enforcement
from middleware import service_auth_logging as logging_only
from security import service_auth

_SIGNING, _INTERNAL = "c" * 64, "internal-sample"  # pragma: allowlist secret -- fixture values


class _Redis:
    async def get(self, name: str):
        return _SIGNING if name == service_key_name("slm-backend") else None


@pytest.fixture
def client(monkeypatch):
    async def redis_client(**_kwargs):
        return _Redis()

    monkeypatch.setattr(service_auth, "get_async_redis_client", redis_client)
    monkeypatch.setattr(
        enforcement,
        "config",
        SimpleNamespace(
            service_auth_enforcement_mode="true",
            service_auth_override_token="",
            service_auth_circuit_breaker_percentage="100",
            service_auth_rate_limit_window="60",
            service_auth_rate_limit_max_failures="1000",
        ),
    )
    monkeypatch.setenv("AUTOBOT_INTERNAL_API_KEY", _INTERNAL)
    monkeypatch.setenv("SLM_SERVICE_KEY", _SIGNING)
    monkeypatch.delenv("SLM_SERVICE_ID", raising=False)
    app = FastAPI()
    app.middleware("http")(enforcement.enforce_service_auth)

    @app.post(PROPOSAL_PATH)
    async def propose(x_internal_api_key: str = Header("")):
        if x_internal_api_key != _INTERNAL:
            raise HTTPException(status_code=401, detail="internal key")
        return {"ok": True}

    yield TestClient(app)
    enforcement._failed_auth_tracker.clear()  # process-wide: other tests count failures too


def test_the_slms_signed_request_reaches_the_route(client: TestClient) -> None:
    answer = client.post(PROPOSAL_PATH, headers=node_proxy.signed_internal_headers("POST", PROPOSAL_PATH))
    assert (answer.status_code, answer.json()) == (200, {"ok": True})


def test_the_internal_key_alone_is_refused_by_the_middleware(client: TestClient) -> None:
    """What every SLM caller sent before; `authenticated: false` is how the SLM tells this from a key mismatch."""
    answer = client.post(PROPOSAL_PATH, headers=node_proxy.internal_headers())
    assert answer.status_code == 401 and answer.json()["authenticated"] is False


def test_a_signature_for_another_route_or_with_another_key_is_refused(client: TestClient, monkeypatch) -> None:
    other_route = node_proxy.signed_internal_headers("POST", f"{PROPOSAL_PATH}/x")
    assert client.post(PROPOSAL_PATH, headers=other_route).status_code == 401
    monkeypatch.setenv("SLM_SERVICE_KEY", "d" * 64)
    other_key = node_proxy.signed_internal_headers("POST", PROPOSAL_PATH)
    assert client.post(PROPOSAL_PATH, headers=other_key).status_code == 401


def test_the_signature_does_not_replace_the_routes_own_key_check(client: TestClient) -> None:
    headers = {**node_proxy.signed_internal_headers("POST", PROPOSAL_PATH), "X-Internal-API-Key": "wrong"}
    answer = client.post(PROPOSAL_PATH, headers=headers)
    assert answer.status_code == 401 and answer.json() == {"detail": "internal key"}


def test_the_signed_prefix_is_one_the_middleware_enforces() -> None:
    assert enforcement.requires_service_auth(node_proxy.SIGNED_PATH_PREFIX)


@pytest.mark.parametrize("module", [enforcement, logging_only], ids=["enforcement-off", "logging-only"])
@pytest.mark.parametrize("signature, shown", [("e" * 64, "present"), (None, "missing")])
def test_a_failed_check_logs_whether_there_was_a_signature_and_no_part_of_it(
    monkeypatch, module, signature, shown
) -> None:
    refusal, logger = HTTPException(status_code=401, detail="Invalid signature"), MagicMock()
    monkeypatch.setattr(module, "validate_service_auth", AsyncMock(side_effect=refusal))
    monkeypatch.setattr(module, "logger", logger)
    request = MagicMock(method="POST", headers={"X-Service-Signature": signature} if signature else {})
    if module is enforcement:
        asyncio.run(enforcement._log_only_auth_on_path(request, PROPOSAL_PATH))
    else:
        asyncio.run(logging_only.ServiceAuthLoggingMiddleware(MagicMock())._log_auth_result(request))
    call = logger.warning.call_args
    assert call.kwargs["headers"]["X-Service-Signature"] == shown
    assert "eeee" not in str(call)
