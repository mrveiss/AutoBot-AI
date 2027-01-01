# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``/audit/logs`` does what the retired ``/security/audit-log`` did (#22213): one layer's records, reads recorded."""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import audit as audit_api
from api.audit import router
from auth_middleware import check_admin_permission
from middleware.audit_middleware import AuditMiddleware
from services.audit import audit as canonical


@pytest.fixture()
def asked(monkeypatch):
    query = AsyncMock(return_value=[])
    monkeypatch.setattr(canonical, "query_filtered", query)

    @asynccontextmanager
    async def _no_session():
        yield None

    monkeypatch.setattr(audit_api, "db_session_context", _no_session)
    monkeypatch.setattr(audit_api, "actor_names", AsyncMock(return_value={}))
    return query


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.dependency_overrides[check_admin_permission] = lambda: True
    return TestClient(app)


def test_the_security_layers_records_can_be_asked_for_alone(asked):
    answer = _client().get("/api/audit/logs?resource_type=security_layer")
    assert answer.status_code == 200
    assert answer.json()["query"]["resource_type"] == "security_layer"
    assert asked.await_args.args[0].resource_type == "security_layer"


def test_without_the_filter_every_resource_type_is_listed(asked):
    assert _client().get("/api/audit/logs").status_code == 200
    assert asked.await_args.args[0].resource_type is None


def test_the_route_still_requires_an_admin():
    route = next(r for r in router.routes if r.path == "/audit/logs")
    assert check_admin_permission in [d.call for d in route.dependant.dependencies]


@pytest.mark.parametrize("read", ["logs", "session/s1", "user/u1", "failures", "statistics"])
def test_a_read_of_audit_entries_is_recorded(read):
    assert AuditMiddleware(app=FastAPI()).should_audit(f"/api/audit/{read}", "GET")


def test_the_operation_name_list_is_not_recorded():
    assert not AuditMiddleware(app=FastAPI()).should_audit("/api/audit/operations", "GET")
