# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#22387: ``GET /audit/statistics`` names the most active actors, from a bounded count of the trail."""

import contextlib
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.audit import check_admin_permission, router
from services.audit import audit, store

_COUNTS = {"total_logged": 1, "total_failed": 0, "redis_available": True, "entries_last_24h": 9}


def _statistics(top: list | None) -> dict:
    """The ``statistics`` object on the wire when the trail reports *top* as the most active actors."""
    audit_logger = MagicMock(display_host="host", vm_name="vm-a")
    audit_logger.get_statistics = AsyncMock(return_value=dict(_COUNTS))
    audit_logger.get_top_actors = AsyncMock(return_value=top)

    @contextlib.asynccontextmanager
    async def _session():
        yield MagicMock()

    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.dependency_overrides[check_admin_permission] = lambda: True
    with (
        patch("api.audit.get_audit_logger", AsyncMock(return_value=audit_logger)),
        patch("api.audit.db_session_context", _session),
        patch("api.audit.actor_names", AsyncMock(return_value={"u-123": "Ada Admin"})),
    ):
        response = TestClient(app).get("/api/audit/statistics")
    assert response.status_code == 200
    audit_logger.get_top_actors.assert_awaited_once_with(5)
    return response.json()["statistics"]


def test_top_users_carry_id_name_and_count():
    top = _statistics([("u-123", 7), ("service:slm", 2), ("system", 1)])["top_users"]

    assert top == [
        {"user_id": "u-123", "user_name": "Ada Admin", "count": 7},
        {"user_id": "service:slm", "user_name": None, "count": 2},
        {"user_id": "system", "user_name": None, "count": 1},
    ]


def test_an_unreadable_trail_is_null_not_an_empty_list():
    assert _statistics(None)["top_users"] is None


@pytest.mark.asyncio
async def test_the_store_count_is_windowed_grouped_and_limited():
    rows = MagicMock()
    rows.all.return_value = [("u-123", 7)]
    session = MagicMock(execute=AsyncMock(return_value=rows))

    @contextlib.asynccontextmanager
    async def _session():
        yield session

    with patch.object(store, "db_session_context", _session):
        assert await store.count_by_actor(0.0, 5) == [("u-123", 7)]

    sql = str(session.execute.await_args.args[0])
    assert "created_at >=" in sql and "GROUP BY" in sql and "LIMIT" in sql


@pytest.mark.asyncio
async def test_an_unreachable_store_answers_none():
    with patch.object(store, "count_by_actor", AsyncMock(side_effect=OSError("down"))):
        assert await audit.top_actors_since(0.0, 5) is None
