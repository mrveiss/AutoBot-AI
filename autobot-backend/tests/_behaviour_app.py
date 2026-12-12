# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One shared set of helpers for the endpoint ``*_behaviour_test.py`` files (#22754).

Each behaviour test builds a ``FastAPI`` app around one router, overrides its auth dependencies, and
judges the response a caller sees. The pieces every such file needs live here, once: the marker an
internal exception carries (so a leak is detectable), the app and client builders, and the assertion
for the ``@with_error_handling`` envelope.

It lives in ``tests/``, the test-support directory the route/mount readers and the unconnected-code gate skip:
``build_app`` includes a router it receives as a parameter, which no reader can resolve to a router definition.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from autobot_shared.fastapi_validation_handlers import register_validation_error_handlers

#: Text an injected failure carries; it must never appear in a response body.
LEAK = "internal-boom-detail"


def build_app(router: APIRouter, prefix: str, overrides: Mapping[Callable, Callable] | None = None) -> FastAPI:
    """An app mounting *router* under *prefix* with *overrides* as its dependency overrides."""
    application = FastAPI()
    register_validation_error_handlers(application)
    application.include_router(router, prefix=prefix)
    application.dependency_overrides.update(overrides or {})
    return application


def behaviour_client(application: FastAPI) -> TestClient:
    """A client that turns an unhandled server error into a 500 response instead of re-raising it."""
    return TestClient(application, raise_server_exceptions=False)


def assert_error_envelope(
    response, status: int, category: str, operation: str, reason: str | None = None, *, prefix: str
) -> dict:
    """Assert the boundary's envelope (status, category, operation, code prefix, no leak); return its ``details``.

    *prefix* is the ``error_code_prefix`` of the handler's ``@with_error_handling``.
    """
    assert response.status_code == status
    error = response.json()["detail"]["error"]
    assert (error["category"], error["details"]["operation"]) == (category, operation)
    assert error["code"].startswith(f"{prefix}_")
    if reason is not None:
        assert error["details"]["reason"] == reason
    assert LEAK not in response.text
    return error["details"]
