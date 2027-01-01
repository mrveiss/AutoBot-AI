# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""LLC agent heartbeat trigger API (GH#8225).

Routes:
  GET   /api/llc/agents              — list agents + latest heartbeat summary (GH#8549)
  POST  /api/llc/agents/{agent_id}/heartbeat/trigger

Run listing and detail are served by llc/api/runs.py
(GET /api/llc/agents/{agent_id}/runs[/{run_id}]) to avoid prefix collision.
"""

import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from api.user_management.dependencies import get_current_user, require_org_context
from autobot_shared.http_refusal import fixed_refusal, http_refusal
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.redaction import safe_log_text
from llc.deps import SESSION_DEP, assert_company_access
from models.agent_org import AgentOrgNode
from user_management.services import TenantContext

from ..org_role_authority import describe_role_bound
from ..scheduler.dispatch_gate import AgentNotDispatchable, run_block_reason
from ..scheduler.heartbeat_scheduler import get_heartbeat_scheduler
from ..services.agent_presence_queries import agent_org_nodes_with_latest_heartbeat

logger = get_logger(__name__)
router = APIRouter(prefix="/agents", tags=["llc-agents"])


class AgentHeartbeatTriggerResponse(BaseModel):
    run_id: uuid.UUID
    status: str


@router.get("", response_model=List[Dict[str, Any]])
async def list_agents(
    company_id: Optional[str] = Query(None, description="Filter by company UUID"),
    session: AsyncSession = SESSION_DEP,
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> List[Dict[str, Any]]:
    """List LLC agents for the org with their latest heartbeat summary (GH#8549, #11366).

    Returns the full company roster from the org chart (``AgentOrgNode``) — every
    agent, not just those with heartbeat history — each with its human-readable
    name and its latest heartbeat run (LEFT JOIN) for status.  This lets assignee
    pickers (Routines, Heartbeat monitor) list freshly-provisioned agents and show
    names instead of opaque ids.
    """
    effective_company_id = company_id or str(ctx.org_id)
    # The query's company can differ from the caller's context (the header wins there), so it is checked itself.
    assert_company_access(ctx, effective_company_id)

    result = await session.execute(
        agent_org_nodes_with_latest_heartbeat(effective_company_id).order_by(AgentOrgNode.name)
    )

    return [_agent_row(node, run) for node, run in result.all()]


def _agent_row(node: AgentOrgNode, run: Any) -> Dict[str, Any]:
    """One agent in the list, with whether it can run and, when not, why (#20519)."""
    reason = run_block_reason(node.status, node.adapter_type, node.adapter_config, org_role=node.org_role)
    return {
        # Logical agent_id slug — kept as `id` for backward compatibility with
        # the heartbeat monitor; also exposed explicitly as `agent_id`.
        "id": node.agent_id,
        "agent_id": node.agent_id,
        # UUID PK — the keyspace work-item / routine assignees are stored in
        # (llc_work_items.assignee_agent_id); assignee pickers POST this value.
        "org_node_id": str(node.id),
        "name": node.name,
        "org_role": node.org_role,
        # #16950: the bound this role runs under, and what its adapter cannot enforce.
        "role_bound": describe_role_bound(node.org_role, node.adapter_type),
        "title": node.title,
        "created_by_user_id": str(node.created_by_user_id) if node.created_by_user_id else None,
        "adapter_type": node.adapter_type or "",
        "can_run": reason is None,
        "cannot_run_reason": reason,
        "heartbeat_enabled": node.heartbeat_enabled,
        "last_heartbeat_at": (
            run.started_at.isoformat()
            if run is not None and run.started_at
            else (node.last_heartbeat_at.isoformat() if node.last_heartbeat_at else None)
        ),
        "last_run_status": run.status if run is not None else None,
        "current_run_started_at": (
            run.started_at.isoformat() if run is not None and run.status == "running" and run.started_at else None
        ),
    }


def _owned_by_caller(agent_company: object, org_id: object) -> bool:
    """True only when both ids are known and equal; two unknown ids prove no ownership."""
    return agent_company is not None and agent_company == org_id


@router.post(
    "/{agent_id}/heartbeat/trigger",
    response_model=AgentHeartbeatTriggerResponse,
    status_code=202,
)
async def trigger_heartbeat(
    agent_id: str,
    session: AsyncSession = SESSION_DEP,
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> AgentHeartbeatTriggerResponse:
    """Manually trigger a heartbeat run for *agent_id* immediately.

    Requires an authenticated user with org context. The agent must belong to
    the caller's organization — cross-tenant triggers are rejected with 404
    (same response as "not found" to prevent agent-ID enumeration).
    """
    sched = get_heartbeat_scheduler()
    try:
        run, agent_cfg = await sched.trigger_manual(session, agent_id)
    except AgentNotDispatchable as exc:
        # An agent outside this company stays a 404: the reason would confirm it exists.
        if not _owned_by_caller(exc.company_id, ctx.org_id):
            raise HTTPException(
                status_code=404,
                detail=f"Agent {agent_id!r} not found or not configured",
            )
        raise http_refusal(409, exc, scope="agents.trigger_heartbeat") from None
    except ValueError as exc:
        logger.error("Exception in API handler: %s", safe_log_text(repr(exc)))
        raise fixed_refusal(404)

    agent_company = agent_cfg.get("company_id")
    if ctx.org_id is None or (agent_company is not None and agent_company != ctx.org_id):
        # Return 404 (not 403) to prevent cross-tenant agent-ID enumeration oracle
        raise HTTPException(status_code=404, detail=f"Agent {agent_id!r} not found or not configured")

    await session.commit()
    sched.dispatch_run(agent_cfg, run.id)
    return AgentHeartbeatTriggerResponse(run_id=run.id, status=run.status)
