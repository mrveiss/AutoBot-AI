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

try:
    from croniter import croniter as croniter
except ImportError:
    croniter = None  # type: ignore[assignment,misc]  # croniter not installed
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from api.user_management.dependencies import get_current_user, require_org_context
from autobot_shared.http_refusal import fixed_refusal, http_refusal
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.security.redaction import safe_log_text
from autobot_shared.ssot_constants import QueryDefaults
from llc.deps import SESSION_DEP, assert_company_access, service_dep
from user_management.services import TenantContext

from ..models.enums import RoutineProduces, RoutineStatus
from ..scheduler.routine_scheduler import _SCHEDULE_KEY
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
    cron_schedule: str
    assignee_agent_id: Optional[uuid.UUID] = None
    env: Optional[dict] = None
    produces: RoutineProduces = RoutineProduces.NEW_WORK_ITEM
    work_item_template: Optional[dict] = None
    recurring_work_item_id: Optional[uuid.UUID] = None


class RoutineUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    cron_schedule: Optional[str] = None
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
    cron_schedule: str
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
    if croniter is None:
        raise HTTPException(status_code=503, detail="Routine scheduling unavailable — croniter not installed")
    if not croniter.is_valid(body.cron_schedule):
        raise HTTPException(status_code=422, detail=f"Invalid cron expression: {body.cron_schedule!r}")
    routine = await _service().create(
        session,
        company_id,
        body.name,
        body.cron_schedule,
        body.produces,
        body.work_item_template or {},
        assignee_agent_id=body.assignee_agent_id,
        description=body.description,
        env=body.env,
        recurring_work_item_id=body.recurring_work_item_id,
        actor_user_id=acting_user_id(_current_user),
    )
    await session.commit()
    await session.refresh(routine)
    await _sync_schedule(routine.id, body.cron_schedule, nx=True)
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
    new_cron = updates.get("cron_schedule")
    if croniter is None and new_cron is not None:
        raise HTTPException(status_code=503, detail="Routine scheduling unavailable — croniter not installed")
    if new_cron is not None and not croniter.is_valid(new_cron):
        raise HTTPException(status_code=422, detail=f"Invalid cron expression: {new_cron!r}")
    try:
        routine = await _service().update(session, routine_id, actor_user_id=acting_user_id(_current_user), **updates)
    except ValueError:
        raise HTTPException(status_code=404, detail="Routine not found")
    await session.commit()
    await session.refresh(routine)
    new_status = updates.get("status")
    if new_status is not None and new_status != RoutineStatus.ACTIVE:
        await _sync_schedule(routine_id, None, nx=False)  # deactivated: off the schedule
    elif new_status == RoutineStatus.ACTIVE or new_cron is not None:
        await _sync_schedule(routine_id, new_cron or routine.cron_schedule, nx=False)  # re-activated or new cron
    return RoutineRead.model_validate(routine)


async def _sync_schedule(routine_id: uuid.UUID, cron_expr: Optional[str], *, nx: bool) -> None:
    """Put the routine on the schedule at its next fire time, or take it off when *cron_expr* is None.

    Runs after the routine is committed, so it is post-commit work: a failure is logged as a WARNING and the
    route still answers success, because the change is saved (owner decision 2026-11-22, #21332).
    """
    member = f"routine:{routine_id}"
    try:
        redis = await get_async_redis_client()
        if redis is None:
            logger.warning("Routine %s saved but its schedule was not updated: no Redis client", routine_id)
            return
        if cron_expr is None:
            await redis.zrem(_SCHEDULE_KEY, member)
            return
        next_ts: float = croniter(cron_expr, datetime.now(tz=timezone.utc)).get_next(float)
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
