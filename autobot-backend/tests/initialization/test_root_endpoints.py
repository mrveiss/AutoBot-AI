# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Schema tests for the root endpoints registered by ``register_root_endpoints``.

The frontends probe ``HEAD /api/health`` for liveness. A route hidden from the
OpenAPI schema never reaches the generated ``api.ts``, so the frontend API-contract
spec could not tell a served probe from a missing route. The GET and HEAD
operations carry distinct operation ids, so neither collides in the generator.
"""

from fastapi import FastAPI


def _build_app() -> FastAPI:
    from initialization.endpoints import register_root_endpoints

    app = FastAPI()
    register_root_endpoints(app)
    return app


def test_head_health_is_in_openapi_schema():
    """HEAD /api/health must be documented, with its own operation id."""
    item = _build_app().openapi()["paths"]["/api/health"]
    assert item["head"]["operationId"] == "root_health_check_head"


def test_get_and_head_health_operation_ids_are_distinct():
    """Exposing HEAD must not reintroduce a shared operation id with GET."""
    item = _build_app().openapi()["paths"]["/api/health"]
    assert item["get"]["operationId"] == "root_health_check_get"
    assert item["get"]["operationId"] != item["head"]["operationId"]
