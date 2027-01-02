# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#18432: routines run stored specs, a one-off runs once, and the preview matches the scheduler."""

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from croniter import croniter
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import llc.scheduler.routine_scheduler as sched
import llc.scheduler.schedule_reconcile as reconcile
from api.schedules import router as schedules_router
from api.user_management.dependencies import get_current_user, require_org_context
from llc.api.company_timezone import router as timezone_router
from llc.api.routines import _refuse_spent_resume, _schedule_columns
from llc.deps import get_session
from llc.models.enums import RoutineStatus
from llc.services.routine_service import RoutineService
from user_management.services import TenantContext

_PAST_ONCE = {"kind": "once", "timezone": "Europe/Riga", "at": "2026-06-01T09:00"}
_PAST_ONCE_TS = datetime(2026, 6, 1, 6, tzinfo=timezone.utc).timestamp()
_NEW_YEAR = "FREQ=YEARLY;BYMONTH=1;BYMONTHDAY=1;BYHOUR=9;BYMINUTE=0"


def _routine(spec: dict | None, **fields) -> SimpleNamespace:
    base = {"id": uuid.uuid4(), "company_id": uuid.uuid4(), "assignee_agent_id": None, "last_fired_at": None}
    base |= {"status": RoutineStatus.ACTIVE, "cron_schedule": "", "schedule_spec": spec}
    return SimpleNamespace(**(base | fields))


def test_an_older_row_keeps_its_cron_in_utc() -> None:
    old = _routine(None, cron_schedule="0 9 * * 1-5")
    now = datetime(2027, 3, 26, 12, tzinfo=timezone.utc)
    assert sched.routine_spec(old) == {"kind": "cron", "timezone": "UTC", "cron": "0 9 * * 1-5"}
    assert sched.next_fire_ts(sched.routine_spec(old), now, None) == croniter("0 9 * * 1-5", now).get_next(float)


@pytest.mark.parametrize(
    "spec",
    [
        {"kind": "cron", "timezone": "Europe/Riga", "cron": "0 9 1 1 *"},
        {"kind": "calendar", "timezone": "Europe/Riga", "rrule": _NEW_YEAR},
        {"kind": "once", "timezone": "Europe/Riga", "at": "2099-01-01T09:00"},
    ],
)
def test_the_preview_gives_the_instant_the_scheduler_fires_at(spec: dict) -> None:
    app = FastAPI()
    app.include_router(schedules_router, prefix="/schedules")
    app.dependency_overrides[get_current_user] = lambda: {"id": str(uuid.uuid4())}
    body = TestClient(app).post("/schedules/preview", json={"spec": spec, "count": 1}).json()
    previewed = datetime.fromisoformat(body["next_runs"][0])
    assert previewed.timestamp() == sched.next_fire_ts(spec, datetime.now(tz=timezone.utc), None)
    assert previewed.utcoffset().total_seconds() == 2 * 3600


@pytest.mark.parametrize(
    ("payload", "status"),
    [
        ({"spec": {"kind": "cron", "timezone": "UTC", "cron": "0 9 * * 5L"}}, 422),
        ({"spec": {"kind": "cron", "timezone": "UTC", "cron": "0 9 * * *"}, "count": 1000}, 422),
        ({"spec": {"kind": "cron", "timezone": "UTC", "cron": "0 9 * * *"}}, 200),
    ],
)
def test_the_preview_refuses_and_is_bounded(payload: dict, status: int) -> None:
    app = FastAPI()
    app.include_router(schedules_router, prefix="/schedules")
    app.dependency_overrides[get_current_user] = lambda: {"id": str(uuid.uuid4())}
    assert TestClient(app).post("/schedules/preview", json=payload).status_code == status


async def _dispatch(routine: SimpleNamespace, times: int = 1):
    session, record, redis = AsyncMock(), AsyncMock(), AsyncMock()
    context = MagicMock(__aenter__=AsyncMock(return_value=session), __aexit__=AsyncMock(return_value=False))
    with (
        patch("user_management.database.get_async_session_factory", return_value=MagicMock(return_value=context)),
        patch.object(RoutineService, "get", AsyncMock(return_value=routine)),
        patch.object(RoutineService, "record_run", record),
        patch.object(sched, "agent_ref_block_reason", AsyncMock(return_value=None)),
        patch.object(sched, "get_async_redis_client", AsyncMock(return_value=redis)),
    ):
        for _ in range(times):
            await sched.RoutineScheduler()._dispatch_routine(str(routine.id))
    return session, record, redis


async def test_a_one_off_runs_once_even_when_claimed_twice() -> None:
    routine = _routine(_PAST_ONCE)
    session, record, redis = await _dispatch(routine, times=2)
    record.assert_awaited_once()
    assert routine.status == RoutineStatus.PAUSED
    redis.zadd.assert_not_awaited()
    session.refresh.assert_any_await(routine, with_for_update=True)


@pytest.mark.parametrize(
    ("fired", "expected"), [(None, _PAST_ONCE_TS), (datetime(2026, 6, 1, 6, 0, 2, tzinfo=timezone.utc), None)]
)
async def test_after_a_restart_only_a_one_off_that_never_fired_is_scheduled(fired, expected) -> None:
    routine = _routine(_PAST_ONCE, last_fired_at=fired)
    redis = AsyncMock()
    context = MagicMock(__aenter__=AsyncMock(), __aexit__=AsyncMock(return_value=False))
    with (
        patch("user_management.database.get_async_session_factory", return_value=MagicMock(return_value=context)),
        patch.object(RoutineService, "list", AsyncMock(return_value=[routine])),
        patch.object(sched, "get_async_redis_client", AsyncMock(return_value=redis)),
    ):
        await sched.RoutineScheduler()._load_routines()
    scores = [call.args[1][f"routine:{routine.id}"] for call in redis.zadd.await_args_list]
    assert scores == ([] if expected is None else [expected])


def test_a_request_writes_one_schedule_and_keeps_an_unchanged_one() -> None:
    calendar = {"kind": "calendar", "timezone": "Europe/Riga", "rrule": _NEW_YEAR}
    assert _schedule_columns(None, calendar) == {"cron_schedule": "", "schedule_spec": calendar}
    zoned = {"kind": "cron", "timezone": "Europe/Riga", "cron": "0 9 * * *"}
    assert _schedule_columns(None, zoned) == {"cron_schedule": "0 9 * * *", "schedule_spec": zoned}
    stored = _routine(_PAST_ONCE)
    assert _schedule_columns(None, dict(_PAST_ONCE), stored)["schedule_spec"] == _PAST_ONCE
    for cron, spec, code in [
        ("0 9 * * *", calendar, "schedule.conflicting_fields"),
        (None, dict(_PAST_ONCE), "schedule.once_in_past"),
        ("0 9 * * 5L", None, "schedule.cron_extension_unsupported"),
    ]:
        with pytest.raises(HTTPException) as refused:
            _schedule_columns(cron, spec)
        assert (refused.value.status_code, refused.value.detail["error_code"]) == (422, code)


@pytest.mark.parametrize("spec", [None, {"kind": "calendar", "timezone": "Europe/Riga", "rrule": _NEW_YEAR}])
def test_an_empty_cron_is_refused_and_never_wipes_a_spec(spec: dict | None) -> None:
    stored = _routine(spec)  # cron_schedule is "" for a calendar or one-off routine
    with pytest.raises(HTTPException) as refused:
        _schedule_columns("", None, stored)
    assert refused.value.detail["error_code"] == "schedule.invalid_cron"


def test_an_echoed_cron_keeps_the_zone_and_a_utc_spec_changes_it() -> None:
    zoned = {"kind": "cron", "timezone": "Europe/Riga", "cron": "0 9 * * *"}
    stored = _routine(zoned, cron_schedule="0 9 * * *")
    assert _schedule_columns("0 9 * * *", None, stored) == {}
    utc = {**zoned, "timezone": "UTC"}
    assert _schedule_columns(None, utc, stored) == {"cron_schedule": "0 9 * * *", "schedule_spec": utc}


def test_a_fired_one_off_cannot_be_resumed() -> None:
    fired = _routine(_PAST_ONCE, last_fired_at=datetime(2026, 6, 1, 7, tzinfo=timezone.utc))
    with pytest.raises(HTTPException) as refused:
        _refuse_spent_resume(fired, {}, RoutineStatus.ACTIVE)
    assert refused.value.detail["error_code"] == "schedule.once_in_past"
    _refuse_spent_resume(fired, {}, RoutineStatus.PAUSED)
    _refuse_spent_resume(_routine(_PAST_ONCE), {}, RoutineStatus.ACTIVE)  # never ran: it still will


def test_the_reconciler_restores_an_older_routine_by_the_routine_rule() -> None:
    item = reconcile._Wanted(
        "routine:x", "routine", "0 9 * * *", (), sched.routine_spec(_routine(None, cron_schedule="0 9 * * *"))
    )
    with patch.object(reconcile, "_next_fire", MagicMock(side_effect=AssertionError("agents only"))):
        assert reconcile._next_or_report(item) is not None


@pytest.mark.parametrize(
    ("role", "zone", "status"),
    [("owner", "Europe/Riga", 200), ("admin", "Europe/Riga", 403), ("owner", "Mars/Base", 422)],
)
def test_only_the_owner_sets_the_company_zone(role: str, zone: str, status: int) -> None:
    company_id, company, session = uuid.uuid4(), SimpleNamespace(timezone="UTC"), AsyncMock()
    session.get = AsyncMock(return_value=company)
    app = FastAPI()
    app.include_router(timezone_router)
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[get_current_user] = lambda: {"id": str(uuid.uuid4())}
    app.dependency_overrides[require_org_context] = lambda: TenantContext(
        org_id=company_id, user_id=uuid.uuid4(), is_platform_admin=False
    )
    with patch("llc.api.company_timezone.membership_role", AsyncMock(return_value=role)):
        response = TestClient(app).put(f"/companies/{company_id}/timezone", json={"timezone": zone})
    assert response.status_code == status, response.text
    assert company.timezone == (zone if status == 200 else "UTC")
