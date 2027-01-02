# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""LLC heartbeat run management API (GH#8228).

Routes:
  GET    /api/llc/agents/{agent_id}/runs         — list runs (paginated, filterable)
  GET    /api/llc/agents/{agent_id}/runs/{run_id} — run detail
  POST   /api/llc/agents/{agent_id}/runs/{run_id}/cancel — manual cancel (board only)
"""

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.user_management.dependencies import get_current_user, require_org_context
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_constants import QueryDefaults
from llc.deps import SESSION_DEP, log_unexpected
from user_management.services import TenantContext

from ..adapters import get_adapter_for_agent
from ..models.activity import ActorType
from ..models.enums import LLCRunStatus, stored_run_statuses
from ..models.heartbeat_run import LLCHeartbeatRun
from ..scheduler.run_status import consume_wakeup
from ..services.run_checkouts import ReleaseWhy, drop_released_fences, release_checkouts_for_run
from ._common import acting_user_id

logger = get_logger(__name__)

#: Diary entries are long texts, so a page of them is shorter than the platform default.
_DIARY_PAGE_SIZE = 20

router = APIRouter(prefix="/agents", tags=["llc-runs"])

# GH#9851: org-scoped heartbeat-run feed for the company dashboard. The
# per-agent feed lives under /agents/{agent_id}/runs; this is the unfiltered
# org view the dashboard's "recent runs" panel needs.
heartbeat_runs_router = APIRouter(prefix="/heartbeat-runs", tags=["llc-runs"])


def _run_to_dict(run: LLCHeartbeatRun) -> Dict[str, Any]:
    return {
        "id": str(run.id),
        "company_id": str(run.company_id),
        "agent_id": run.agent_id,
        "invocation_source": run.invocation_source,
        "status": run.status,
        "work_item_id": str(run.work_item_id) if run.work_item_id else None,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "error": run.error,
        "external_run_id": run.external_run_id,
        "created_at": run.created_at.isoformat() if run.created_at else None,
    }


@router.get("/{agent_id}/runs", response_model=List[Dict[str, Any]])
async def list_runs(
    agent_id: str,
    status: Optional[str] = Query(None),
    limit: int = Query(QueryDefaults.DEFAULT_PAGE_SIZE, ge=1, le=200),
    offset: int = Query(0, ge=0),
    session: AsyncSession = SESSION_DEP,
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> List[Dict[str, Any]]:
    """List heartbeat runs for an agent, newest first."""
    q = select(LLCHeartbeatRun).where(
        LLCHeartbeatRun.agent_id == agent_id,
        LLCHeartbeatRun.company_id == ctx.org_id,
    )
    if status:
        q = q.where(LLCHeartbeatRun.status.in_(stored_run_statuses(status)))
    q = q.order_by(LLCHeartbeatRun.created_at.desc()).limit(limit).offset(offset)
    result = await session.execute(q)
    return [_run_to_dict(r) for r in result.scalars().all()]


@heartbeat_runs_router.get("", response_model=List[Dict[str, Any]])
async def list_org_heartbeat_runs(
    status: Optional[str] = Query(None),
    limit: int = Query(QueryDefaults.DEFAULT_PAGE_SIZE, ge=1, le=200),
    offset: int = Query(0, ge=0),
    session: AsyncSession = SESSION_DEP,
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> List[Dict[str, Any]]:
    """List heartbeat runs across the whole org, newest first (GH#9851)."""
    q = select(LLCHeartbeatRun).where(LLCHeartbeatRun.company_id == ctx.org_id)
    if status:
        q = q.where(LLCHeartbeatRun.status.in_(stored_run_statuses(status)))
    q = q.order_by(LLCHeartbeatRun.created_at.desc()).limit(limit).offset(offset)
    result = await session.execute(q)
    return [_run_to_dict(r) for r in result.scalars().all()]


@router.get("/{agent_id}/runs/{run_id}")
async def get_run(
    agent_id: str,
    run_id: str,
    session: AsyncSession = SESSION_DEP,
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> Dict[str, Any]:
    """Get a single heartbeat run with context snapshot."""
    try:
        run_uuid = uuid.UUID(run_id)
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid run_id UUID format")
    result = await session.execute(
        select(LLCHeartbeatRun).where(
            LLCHeartbeatRun.agent_id == agent_id,
            LLCHeartbeatRun.id == run_uuid,
            LLCHeartbeatRun.company_id == ctx.org_id,
        )
    )
    run = result.scalar_one_or_none()
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    data = _run_to_dict(run)
    data["context_snapshot"] = run.context_snapshot
    return data


def _cancel_release(current_user: dict) -> ReleaseWhy:
    """Why a cancel releases the run's checkouts: the cancelling person's act, or the system's for any other caller."""
    user_id = acting_user_id(current_user)
    return ReleaseWhy(
        reason=LLCRunStatus.CANCELLED.value,
        source="run_cancel",
        actor_type=ActorType.USER if user_id else ActorType.SYSTEM,
        actor_id=user_id,
    )


@router.post("/{agent_id}/runs/{run_id}/cancel", status_code=200)
async def cancel_run(
    agent_id: str,
    run_id: str,
    session: AsyncSession = SESSION_DEP,
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> Dict[str, Any]:
    """Manual run cancel (board only).

    Sets run status = cancelled, calls adapter.cancel() best-effort,
    and releases every work-item checkout the run made (and their Redis fences). The wakeup request the run was
    for is used up with it, so a run cancelled before it started is not started again.
    """
    try:
        run_uuid = uuid.UUID(run_id)
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid run_id UUID format")
    result = await session.execute(
        select(LLCHeartbeatRun).where(
            LLCHeartbeatRun.agent_id == agent_id,
            LLCHeartbeatRun.id == run_uuid,
            LLCHeartbeatRun.company_id == ctx.org_id,
        )
    )
    run = result.scalar_one_or_none()
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")

    if run.status not in ("queued", "running"):
        raise HTTPException(
            status_code=409,
            detail=f"Cannot cancel run with status '{run.status}'",
        )

    # Update run status
    run.status = "cancelled"
    run.finished_at = datetime.now(tz=timezone.utc)
    session.add(run)

    # Best-effort adapter cancel
    try:
        adapter = await get_adapter_for_agent(agent_id)
        if adapter is not None:
            await adapter.cancel({}, run_id)
    except Exception:
        pass

    # Every checkout this run made, by the run's own key: the DB claim and, after the commit, its fence.
    released = await release_checkouts_for_run(session, run, _cancel_release(_current_user))
    await session.execute(consume_wakeup(run.id, run.agent_id))

    await session.commit()
    await drop_released_fences(released)
    return _run_to_dict(run)


async def _agent_belongs_to_org(session: AsyncSession, agent_id: str, org_id: Any) -> bool:
    """True when *agent_id* has run for *org_id* (#13771).

    ``LLCHeartbeatRun`` is the agent-to-company binding the other routes in this
    router already scope on; reusing it avoids inventing a second notion of
    which company an agent belongs to.
    """
    result = await session.execute(
        select(LLCHeartbeatRun.id)
        .where(
            LLCHeartbeatRun.agent_id == agent_id,
            LLCHeartbeatRun.company_id == org_id,
        )
        .limit(1)
    )
    return result.scalar_one_or_none() is not None


@router.get("/{agent_id}/diary", response_model=List[Dict[str, Any]])
async def get_agent_diary(
    agent_id: str,
    limit: int = Query(_DIARY_PAGE_SIZE, ge=1, le=100),
    offset: int = Query(0, ge=0),
    date_from: Optional[str] = Query(None, description="ISO date filter start (YYYY-MM-DD)"),
    date_to: Optional[str] = Query(None, description="ISO date filter end (YYYY-MM-DD)"),
    session: AsyncSession = SESSION_DEP,
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> List[Dict[str, Any]]:
    """Return diary entries for an agent, newest first.

    Reads from the KB via ``AgentDiaryService``.  Supports ``limit``/``offset``
    pagination and optional ``date_from``/``date_to`` filters (inclusive).

    Diary entries carry no tenant dimension of their own, so the agent is bound
    to a company the same way the sibling run routes above do it (#13771): via
    ``LLCHeartbeatRun``. An agent that has never run for the caller's company
    reads as empty rather than 404, so the response cannot be used to probe
    which agent ids exist elsewhere.
    """
    if not await _agent_belongs_to_org(session, agent_id, ctx.org_id):
        return []

    try:
        from memory.agent_diary import AgentDiaryService

        diary = AgentDiaryService()
        entries = await diary.read(agent_name=agent_id, last_n=limit + offset)
    except Exception as exc:
        log_unexpected(logger, f"runs.get_agent_diary {agent_id}", exc)
        return []

    if date_from or date_to:

        def _in_range(entry: Dict[str, Any]) -> bool:
            ts = (entry.get("metadata") or {}).get("diary_timestamp", "")
            if not ts:
                return True
            date_str = ts[:10]
            if date_from and date_str < date_from:
                return False
            if date_to and date_str > date_to:
                return False
            return True

        entries = [e for e in entries if _in_range(e)]

    return entries[offset : offset + limit]
