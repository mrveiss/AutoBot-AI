# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""``operation_group=secret`` narrows ``/audit/logs`` and ``/audit/statistics`` on the server (#20173)."""

import contextlib
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi import FastAPI

from api.audit import check_admin_permission, router
from api.secrets_audit import SECRET_OPERATIONS
from services import audit_logger as audit_logger_module
from services.audit import store
from services.audit.taxonomy import AuditAction, AuditCategory, AuditEvent
from tests.helpers._sqlite_test_engine import real_savepoint_session_factory
from user_management.models import AuditLog

_NOW = datetime(2026, 3, 2, tzinfo=timezone.utc)
_RANGE = {"start_time": (_NOW - timedelta(days=1)).isoformat(), "end_time": _NOW.isoformat()}


def _event(action: str, minutes_ago: int) -> AuditEvent:
    at = (_NOW - timedelta(minutes=minutes_ago)).timestamp()
    return AuditEvent(category=AuditCategory.SECURITY, action=action, actor_id="alice", occurred_at=at)


@pytest.fixture
async def trail():
    """Two secret rows, both older than three rows of other operations."""
    async for factory in real_savepoint_session_factory([AuditLog.__table__]):

        @contextlib.asynccontextmanager
        async def session_context():
            async with factory() as session:
                yield session
                await session.commit()

        with patch.object(store, "db_session_context", session_context):
            for minutes, action in enumerate(["file.delete", "auth.login", "file.upload"]):
                await store.insert_event(_event(action, minutes))
            await store.insert_event(_event("secret.create", 10))
            await store.insert_event(_event("secret.delete", 11))
            yield


@contextlib.asynccontextmanager
async def _user_session():
    yield MagicMock()


async def _get(path: str, **params):
    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.dependency_overrides[check_admin_permission] = lambda: True
    with patch.multiple(
        "api.audit",
        get_audit_logger=AsyncMock(return_value=audit_logger_module.AuditLogger()),
        db_session_context=_user_session,
        actor_names=AsyncMock(return_value={"alice": "Alice"}),
    ):
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.get(f"/api/audit/{path}", params={**_RANGE, **params})


def test_the_secret_operations_are_all_spelled_under_one_domain() -> None:
    assert all(name.startswith("secret.") for name in SECRET_OPERATIONS.values())


async def test_a_page_holds_secret_rows_only_and_pages_over_them(trail) -> None:
    first = (await _get("logs", operation_group="secret", limit=1)).json()
    second = (await _get("logs", operation_group="secret", limit=1, offset=1)).json()
    assert [e["operation"] for e in first["entries"]] == ["secret.create"]
    assert [e["operation"] for e in second["entries"]] == ["secret.delete"]
    assert (first["has_more"], second["has_more"]) == (True, False)
    assert first["entries"][0]["user_name"] == "Alice"


async def test_an_operation_narrows_within_the_group(trail) -> None:
    inside = (await _get("logs", operation_group="secret", operation="secret.delete")).json()
    outside = (await _get("logs", operation_group="secret", operation="file.delete")).json()
    assert [e["operation"] for e in inside["entries"]] == ["secret.delete"]
    assert outside["entries"] == []


async def test_the_statistics_count_the_same_group(trail) -> None:
    figures = (await _get("statistics", operation_group="secret")).json()["statistics"]
    assert figures["total_entries"] == 2
    assert {item["operation"] for item in figures["top_operations"]} == {"secret.create", "secret.delete"}


async def test_the_group_holds_the_removal_of_duplicate_secrets(trail) -> None:
    cleanup = AuditAction.SECRET_DUPLICATE_CLEANUP.value
    await store.insert_event(_event(cleanup, 12))
    whole = (await _get("logs", operation_group="secret")).json()
    narrowed = (await _get("logs", operation_group="secret", operation=cleanup)).json()
    assert cleanup in [e["operation"] for e in whole["entries"]]
    assert [e["operation"] for e in narrowed["entries"]] == [cleanup]


async def test_an_unknown_group_is_refused(trail) -> None:
    assert (await _get("logs", operation_group="everything")).status_code == 422
