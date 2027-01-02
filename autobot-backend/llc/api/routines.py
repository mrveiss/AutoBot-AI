# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""LLC Routines API routes (GH#8229).

Routes:
  GET    /api/llc/companies/{company_id}/routines
  POST   /api/llc/companies/{company_id}/routines
  GET    /api/llc/routines/{routine_id}
  PATCH  /api/llc/routines/{routine_id}
  DELETE /api/llc/routines/{routine_id}
  GET    /api/llc/routines/{routine_id}/runs
  POST   /api/llc/routines/{routine_id}/trigger

Tenant isolation (#12215): every handler requires ``require_org_context`` and
enforces ``assert_company_access`` — company-scoped routes against the path
``company_id``, resource-scoped routes against the fetched routine's
``company_id`` (see ``docs/llc/tenant-context.md``). Previously this router
had no tenant check at all: any authenticated user could list/create routines
for an arbitrary company, or read/update/delete/trigger any other company's
routine by UUID.
"""

import time
import uuid
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from api.schemas_schedule import ScheduleSpec
from api.user_management.dependencies import get_current_user, require_org_context
from autobot_shared.http_refusal import fixed_refusal, http_refusal
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.schedule_spec import ScheduleError, check_schedule_spec
from autobot_shared.security.redaction import safe_log_text
from autobot_shared.ssot_constants import QueryDefaults
from llc.deps import SESSION_DEP, assert_company_access, service_dep
from user_management.services import TenantContext

from ..models.enums import RoutineProduces, RoutineStatus
from ..scheduler.routine_scheduler import _SCHEDULE_KEY, next_fire_ts, routine_spec
from ..services.routine_service import RoutineService
from ._common import acting_user_id
from ._named_agent import require_member_targets

logger = get_logger(__name__)
router = APIRouter(tags=["llc-routines"])
_service = service_dep(RoutineService)


# ------------------------------------------------------------------
# Schemas
# ------------------------------------------------------------------


class RoutineCreate(BaseModel):
    name: str
    description: Optional[str] = None
    # Exactly one of the two (#18432): a bare cron string is read in UTC.
    cron_schedule: Optional[str] = None
    schedule_spec: Optional[ScheduleSpec] = None
    assignee_agent_id: Optional[uuid.UUID] = None
    env: Optional[dict] = None
    produces: RoutineProduces = RoutineProduces.NEW_WORK_ITEM
    work_item_template: Optional[dict] = None
    recurring_work_item_id: Optional[uuid.UUID] = None


class RoutineUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    cron_schedule: Optional[str] = None
    schedule_spec: Optional[ScheduleSpec] = None
    assignee_agent_id: Optional[uuid.UUID] = None
    status: Optional[RoutineStatus] = None
    env: Optional[dict] = None
    produces: Optional[RoutineProduces] = None
    work_item_template: Optional[dict] = None
    recurring_work_item_id: Optional[uuid.UUID] = None


class RoutineRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    company_id: uuid.UUID
    name: str
    description: Optional[str]
    cron_schedule: str  # empty for a calendar or one-off schedule
    schedule_spec: Optional[dict] = None
    assignee_agent_id: Optional[uuid.UUID]
    status: RoutineStatus
    env: Optional[dict]
    produces: RoutineProduces
    work_item_template: Optional[dict]
    recurring_work_item_id: Optional[uuid.UUID]
    last_fired_at: Optional[datetime]
    created_at: datetime
    updated_at: datetime


class RoutineRunRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    routine_id: uuid.UUID
    heartbeat_run_id: Optional[uuid.UUID]
    work_item_id: Optional[uuid.UUID]
    status: str
    started_at: Optional[datetime]
    finished_at: Optional[datetime]
    created_at: datetime


class RoutineTriggerResponse(BaseModel):
    routine_id: uuid.UUID
    message: str = "Routine scheduled for immediate execution"


async def _load_owned_routine(session: AsyncSession, routine_id: uuid.UUID, ctx: TenantContext):
    """Fetch a routine by id; 404 if missing or owned by another company.

    Shared IDOR guard for the resource-level routine routes (#12215), mirrors
    ``llc.deps.load_authorized`` — 404 (not 403) so a cross-tenant caller
    can't distinguish "not my routine" from "doesn't exist".
    """
    routine = await _service().get(session, routine_id)
    if routine is None:
        raise HTTPException(status_code=404, detail="Routine not found")
    assert_company_access(ctx, routine.company_id)
    return routine


def _refused_schedule(code: str, params: Optional[dict] = None) -> HTTPException:
    return HTTPException(status_code=422, detail={"error_code": code, "error_params": params or {}})


def _schedule_columns(cron: Optional[str], spec: Optional[dict], stored=None) -> dict:
    """The two schedule columns to write for a request; empty when it names no schedule.

    A value equal to what *stored* already has is not validated again, so editing a routine with an
    older cron or a past one-off keeps working. An echoed cron writes nothing: the stored zone stays.
    """
    if cron is not None and spec is not None:
        raise _refused_schedule("schedule.conflicting_fields")
    if spec is None and cron is None:
        return {}
    if spec is None and stored is not None and cron and cron == stored.cron_schedule:
        return {}
    if stored is None or spec is None or spec != routine_spec(stored):
        try:
            check_schedule_spec(
                spec or {"kind": "cron", "timezone": "UTC", "cron": cron}, datetime.now(tz=timezone.utc)
            )
        except ScheduleError as refused:
            raise _refused_schedule(refused.code, refused.params) from None
    if spec is None:
        return {"cron_schedule": cron, "schedule_spec": None}
    return {"cron_schedule": spec.get("cron", ""), "schedule_spec": spec}


def _refuse_spent_resume(stored, schedule: dict, status_wanted: Optional[RoutineStatus]) -> None:
    """A one-off that already ran cannot be made active again: it would never run."""
    if status_wanted != RoutineStatus.ACTIVE:
        return
    spec = schedule["schedule_spec"] if schedule else routine_spec(stored)
    if spec and spec["kind"] == "once":
        if next_fire_ts(spec, datetime.now(tz=timezone.utc), stored.last_fired_at) is None:
            raise _refused_schedule("schedule.once_in_past")


# ------------------------------------------------------------------
# Company-scoped routes
# ------------------------------------------------------------------


@router.get("/companies/{company_id}/routines", response_model=List[RoutineRead])
async def list_routines(
    company_id: uuid.UUID,
    status: Optional[RoutineStatus] = Query(None),
    limit: int = Query(QueryDefaults.DEFAULT_PAGE_SIZE, ge=1, le=200),
    offset: int = Query(0, ge=0),
    session: AsyncSession = SESSION_DEP,
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> List[RoutineRead]:
    assert_company_access(ctx, company_id)
    routines = await _service().list(
        session,
        company_id=company_id,
        status=status,
        limit=limit,
        offset=offset,
    )
    return [RoutineRead.model_validate(r) for r in routines]


@router.post(
    "/companies/{company_id}/routines",
    response_model=RoutineRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_routine(
    company_id: uuid.UUID,
    body: RoutineCreate,
    session: AsyncSession = SESSION_DEP,
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> RoutineRead:
    assert_company_access(ctx, company_id)
    await require_member_targets(session, company_id, None, body.assignee_agent_id)
    spec = body.schedule_spec.model_dump() if body.schedule_spec else None
    schedule = _schedule_columns(body.cron_schedule, spec)
    if not schedule:
        raise _refused_schedule("schedule.conflicting_fields")
    routine = await _service().create(
        session,
        company_id,
        body.name,
        schedule["cron_schedule"],
        body.produces,
        body.work_item_template or {},
        assignee_agent_id=body.assignee_agent_id,
        description=body.description,
        env=body.env,
        recurring_work_item_id=body.recurring_work_item_id,
        schedule_spec=schedule["schedule_spec"],
        actor_user_id=acting_user_id(_current_user),
    )
    await session.commit()
    await session.refresh(routine)
    await _sync_schedule(routine.id, schedule["schedule_spec"] or schedule["cron_schedule"], nx=True)
    return RoutineRead.model_validate(routine)


# ------------------------------------------------------------------
# Resource-level routes
# ------------------------------------------------------------------


@router.get("/routines/{routine_id}", response_model=RoutineRead)
async def get_routine(
    routine_id: uuid.UUID,
    session: AsyncSession = SESSION_DEP,
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> RoutineRead:
    routine = await _load_owned_routine(session, routine_id, ctx)
    return RoutineRead.model_validate(routine)


@router.patch("/routines/{routine_id}", response_model=RoutineRead)
async def update_routine(
    routine_id: uuid.UUID,
    body: RoutineUpdate,
    session: AsyncSession = SESSION_DEP,
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> RoutineRead:
    owned = await _load_owned_routine(session, routine_id, ctx)
    updates = body.model_dump(exclude_unset=True)
    await require_member_targets(session, owned.company_id, None, updates.get("assignee_agent_id"))
    schedule = _schedule_columns(updates.pop("cron_schedule", None), updates.pop("schedule_spec", None), owned)
    updates.update(schedule)
    _refuse_spent_resume(owned, schedule, updates.get("status"))
    try:
        routine = await _service().update(session, routine_id, actor_user_id=acting_user_id(_current_user), **updates)
    except ValueError:
        raise HTTPException(status_code=404, detail="Routine not found")
    await session.commit()
    await session.refresh(routine)
    new_status = updates.get("status")
    if new_status is not None and new_status != RoutineStatus.ACTIVE:
        await _sync_schedule(routine_id, None, nx=False)  # deactivated: off the schedule
    elif new_status == RoutineStatus.ACTIVE or schedule:  # re-activated or new schedule
        await _sync_schedule(routine_id, routine_spec(routine), nx=False, last_fired_at=routine.last_fired_at)
    return RoutineRead.model_validate(routine)


async def _sync_schedule(
    routine_id: uuid.UUID, schedule: "str | dict | None", *, nx: bool, last_fired_at: Optional[datetime] = None
) -> None:
    """Put the routine on the schedule at its next fire time; take it off when it has none.

    *schedule* is a stored spec, a bare cron string (UTC), or None to deactivate.

    Runs after the routine is committed, so it is post-commit work: a failure is logged as a WARNING and the
    route still answers success, because the change is saved (owner decision 2026-11-22, #21332).
    """
    member = f"routine:{routine_id}"
    try:
        redis = await get_async_redis_client()
        if redis is None:
            logger.warning("Routine %s saved but its schedule was not updated: no Redis client", routine_id)
            return
        spec = {"kind": "cron", "timezone": "UTC", "cron": schedule} if isinstance(schedule, str) else schedule
        next_ts = None if spec is None else next_fire_ts(spec, datetime.now(tz=timezone.utc), last_fired_at)
        if next_ts is None:
            await redis.zrem(_SCHEDULE_KEY, member)
            return
        await redis.zadd(_SCHEDULE_KEY, {member: next_ts}, nx=nx)
    except Exception as exc:  # noqa: BLE001 - the routine is committed; the schedule write is follow-up work
        logger.warning("Routine %s saved but its schedule write failed: %s", routine_id, safe_log_text(repr(exc)))


@router.delete("/routines/{routine_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_routine(
    routine_id: uuid.UUID,
    session: AsyncSession = SESSION_DEP,
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> None:
    await _load_owned_routine(session, routine_id, ctx)
    await _service().delete(session, routine_id, actor_user_id=acting_user_id(_current_user))
    await session.commit()


@router.get("/routines/{routine_id}/runs", response_model=List[RoutineRunRead])
async def list_routine_runs(
    routine_id: uuid.UUID,
    limit: int = Query(QueryDefaults.DEFAULT_PAGE_SIZE, ge=1, le=200),
    offset: int = Query(0, ge=0),
    session: AsyncSession = SESSION_DEP,
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> List[RoutineRunRead]:
    await _load_owned_routine(session, routine_id, ctx)
    runs = await _service().list_runs(session, routine_id, limit=limit, offset=offset)
    return [RoutineRunRead.model_validate(r) for r in runs]


@router.post(
    "/routines/{routine_id}/trigger",
    response_model=RoutineTriggerResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def trigger_routine(
    routine_id: uuid.UUID,
    session: AsyncSession = SESSION_DEP,
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> RoutineTriggerResponse:
    routine = await _load_owned_routine(session, routine_id, ctx)
    if routine.status != RoutineStatus.ACTIVE:
        raise HTTPException(status_code=409, detail="Routine is not active")
    # Schedule for immediate dispatch — the scheduler creates the run record when it fires,
    # preventing the double-run that would occur if we called record_run here too.
    await _schedule_now(routine_id)
    return RoutineTriggerResponse(routine_id=routine_id)


async def _schedule_now(routine_id: uuid.UUID) -> None:
    """Put the routine on the schedule for immediate dispatch; 503 when nothing was scheduled (#22003)."""
    redis = await get_async_redis_client()
    if redis is None:
        logger.error("Routine %s trigger refused: no Redis client, nothing was scheduled", routine_id)
        raise fixed_refusal(status.HTTP_503_SERVICE_UNAVAILABLE)
    try:
        await redis.zadd(_SCHEDULE_KEY, {f"routine:{routine_id}": time.time()}, nx=False)
    except Exception as exc:  # noqa: BLE001 - any Redis failure means the trigger was not scheduled
        logger.error("Routine %s trigger refused: schedule write failed: %s", routine_id, safe_log_text(repr(exc)))
        raise http_refusal(status.HTTP_503_SERVICE_UNAVAILABLE, exc, scope="routines.trigger") from None
