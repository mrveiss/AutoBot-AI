# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""``GET /audit/statistics`` answers with counts the audit store made (#21513).

The store runs against an in-memory SQLite table, so the grouped query and the filters are the real ones.
"""

import contextlib
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from api.audit import check_admin_permission, router
from services import audit_logger as audit_logger_module
from services.audit import store
from services.audit.taxonomy import AuditCategory, AuditEvent
from tests.helpers._sqlite_test_engine import real_savepoint_session_factory
from user_management.models import AuditLog

_AT = datetime(2026, 3, 1, 12, tzinfo=timezone.utc).timestamp()
_RANGE = {"start_time": "2026-03-01T00:00:00+00:00", "end_time": "2026-03-02T00:00:00+00:00"}


def _event(outcome: str, actor: str = "alice", action: str = "file.delete", at: float = _AT, **kw) -> AuditEvent:
    return AuditEvent(
        category=AuditCategory.SECURITY, action=action, actor_id=actor, outcome=outcome, occurred_at=at, **kw
    )


@pytest.fixture
async def trail():
    """A real ``audit_logs`` table the store reads; call it with events to write them."""
    async for factory in real_savepoint_session_factory([AuditLog.__table__]):

        @contextlib.asynccontextmanager
        async def session_context():
            async with factory() as session:
                yield session
                await session.commit()

        async def write(*events: AuditEvent) -> None:
            for event in events:
                await store.insert_event(event)

        with patch.object(store, "db_session_context", session_context):
            yield write


@contextlib.asynccontextmanager
async def _user_session():
    yield MagicMock()


async def _get(params: dict | None = None, names: dict | None = None, admin=lambda: True, path="statistics"):
    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.dependency_overrides[check_admin_permission] = admin
    logger = audit_logger_module.AuditLogger()
    service = MagicMock(get_user_by_username=AsyncMock(return_value=None))
    with patch.multiple(
        "api.audit",
        get_audit_logger=AsyncMock(return_value=logger),
        db_session_context=_user_session,
        UserService=MagicMock(return_value=service),
        actor_names=AsyncMock(return_value=names or {}),
    ):
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.get(f"/api/audit/{path}", params=params or _RANGE)


async def _figures(params: dict | None = None, **kw) -> dict:
    response = await _get(params, **kw)
    assert response.status_code == 200, response.text
    return response.json()["statistics"]


async def test_counts_each_result_and_leaves_attempted_out_of_the_rate(trail) -> None:
    outcomes = ["success"] * 3 + ["denied", "failed", "error", "attempted", "attempted", "verified"]
    await trail(*(_event(o) for o in outcomes))
    got = await _figures()
    assert {k: got[k] for k in got if k.endswith("_count")} == {
        "success_count": 3,
        "denied_count": 1,
        "failed_count": 1,
        "error_count": 1,
        "attempted_count": 2,
        "other_count": 1,
    }
    assert got["total_entries"] == 9
    assert got["success_rate"] == 50.0  # 3 of the 6 success, denied, failed and error rows


async def test_outcomes_outside_the_vocabulary_do_not_move_the_rate(trail) -> None:
    await trail(*(_event(o) for o in ["success", "failed", "approved", "verified", "pending"]))
    got = await _figures()
    assert (got["success_rate"], got["other_count"], got["total_entries"]) == (50.0, 3, 5)


async def test_refused_accesses_are_not_hidden_behind_one_success(trail) -> None:
    await trail(_event("success"), *(_event("failure") for _ in range(99)))
    got = await _figures()
    assert (got["success_rate"], got["failed_count"], got["other_count"]) == (1.0, 99, 0)


@pytest.mark.parametrize(
    ("stored", "counted_as"),
    [
        ("ok", "success"),
        ("granted", "success"),
        ("released", "success"),
        ("completed", "success"),
        ("blocked", "denied"),
        ("refused", "denied"),
        ("rejected", "denied"),
        ("not_owned", "denied"),
        ("failure", "failed"),
        ("lost", "failed"),
        ("cancelled", "error"),
        ("redis_error", "error"),
        ("redis_unavailable", "error"),
        ("admitted", "attempted"),
        ("approved", "other"),
        ("verified", "other"),
    ],
)
async def test_a_stored_word_is_counted_as_its_result(trail, stored, counted_as) -> None:
    await trail(_event(stored))
    got = await _figures()
    assert [k for k in got if k.endswith("_count") and got[k]] == [f"{counted_as}_count"]


async def test_the_list_filtered_on_a_result_shows_its_other_spellings_unchanged(trail) -> None:
    await trail(_event("failure"), _event("failed"), _event("success"))
    body = (await _get({**_RANGE, "result": "failed"}, path="logs")).json()
    assert sorted((e["result"], e["result_group"]) for e in body["entries"]) == [
        ("failed", "failed"),
        ("failure", "failed"),
    ]


async def test_a_user_filter_that_matches_nobody_counts_nothing(trail) -> None:
    await trail(_event("success"))
    got = await _figures({**_RANGE, "user_id": "nobody"})
    assert (got["total_entries"], got["top_users"]) == (0, [])
    assert "success_rate" not in got


@pytest.mark.parametrize("path", ["logs", "statistics"])
@pytest.mark.parametrize("name", ["start_time", "end_time"])
async def test_a_malformed_time_is_refused_as_such(trail, path, name) -> None:
    response = await _get({**_RANGE, name: "yesterday"}, path=path)
    assert response.status_code == 422


@pytest.mark.parametrize("outcomes", [[], ["attempted"], ["approved", "verified"]])
async def test_a_rate_without_a_denominator_is_absent(trail, outcomes) -> None:
    await trail(*(_event(o) for o in outcomes))
    got = await _figures()
    assert got["total_entries"] == len(outcomes)
    assert "success_rate" not in got


@pytest.mark.parametrize(
    ("param", "value"),
    [("operation", "file.upload"), ("user_id", "bob"), ("session_id", "s-2"), ("vm_name", "redis")],
)
async def test_the_list_filters_narrow_the_figures(trail, param, value) -> None:
    wanted = _event("denied", actor="bob", action="file.upload", session_id="s-2", metadata={"vm_name": "redis"})
    await trail(_event("success"), _event("success"), wanted)
    got = await _figures({**_RANGE, param: value})
    assert (got["total_entries"], got["denied_count"], got["success_count"]) == (1, 1, 0)


async def test_rows_outside_the_time_range_are_not_counted(trail) -> None:
    await trail(_event("success"), _event("failed", at=_AT - 3 * 86400))
    got = await _figures()
    assert (got["total_entries"], got["failed_count"]) == (1, 0)


async def test_top_lists_count_the_same_rows_and_name_users(trail) -> None:
    await trail(_event("success", "u-1"), _event("success", "u-1"), _event("failed", "system", "file.upload"))
    got = await _figures(names={"u-1": "Alice"})
    assert got["top_operations"] == [{"operation": "file.delete", "count": 2}, {"operation": "file.upload", "count": 1}]
    assert got["top_users"] == [{"user_id": "u-1", "count": 2, "user_name": "Alice"}, {"user_id": "system", "count": 1}]


async def test_an_unreadable_store_is_an_error_not_zeros(trail) -> None:
    with patch.object(store, "count_grouped", AsyncMock(side_effect=OSError("db down"))):
        response = await _get()
    assert response.status_code == 500
    assert "total_entries" not in response.text


async def test_a_caller_the_list_route_refuses_gets_no_figures() -> None:
    def refuse():
        raise HTTPException(status_code=403, detail="Admin permission required")

    response = await _get(admin=refuse)
    assert response.status_code == 403
    assert "total_entries" not in response.text
