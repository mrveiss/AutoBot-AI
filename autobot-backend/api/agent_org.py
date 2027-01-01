# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Agent Org API (#1405)

Endpoints for agent organizational hierarchy: org tree, chain of command,
direct reports, and org metadata updates with cycle detection.
"""

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from api.agent_org_visibility import AgentVisibility, agent_companies, get_agent_visibility, require_agents
from api.schemas_agent import (
    AgentDelegateRequest,
    AgentStatusItem,
    AgentStatusListResponse,
    AgentSummary,
    ChainOfCommandResponse,
    DelegationResponse,
    DelegationStatusUpdate,
    OrgNodeResponse,
    UpdateOrgRequest,
    UpsertOrgRequest,
)
from api.user_management.dependencies import (
    get_current_user,
    get_db_session,
    get_optional_db_session,
    require_reporting_line_write,
)
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from llc.services.agent_hire_service import HireApprovalRequiredError
from services.agent_activity_feed import get_agent_feeds, with_feed
from services.agent_org_service import AgentOrgService
from services.delegation_service import DelegationService
from user_management.services import TenantContext

logger = get_logger(__name__)
# Every route here requires an authenticated caller (#15794). The router
# carried no dependencies at all, so the whole agent org chart — who reports to
# whom, roles, titles, capabilities — was readable and writable by anyone who
# could reach the port.
#
# Applied at the router rather than per route deliberately: a per-route list is
# a thing to forget when the next endpoint is added here, and the eleven routes
# below are exactly what that omission produced. The two that write
# ``reports_to`` additionally declare ``require_reporting_line_write``, because
# a reporting line is an authority-granting edge (#15765) rather than ordinary
# agent metadata.
router = APIRouter(dependencies=[Depends(get_current_user)])


# -- Fallback: in-memory agents when PG is unavailable (#10511) ------------

# Map from orchestration agent_type to the activity-monitor "type" vocabulary.
_ORCH_TYPE_MAP: Dict[str, str] = {
    "research": "analyzer",
    "librarian": "analyzer",
    "system_commands": "executor",
    "orchestrator": "orchestrator",
}


def _fallback_agents_from_registry() -> List[Dict[str, Any]]:
    """Build agent list from the in-memory AgentCapabilityRegistry when PG is unavailable (#10511).

    Returns the same shape as ``AgentOrgService.get_agent_statuses()`` so the
    caller can treat both sources uniformly.
    """
    try:
        from orchestration.agent_registry import get_default_capability_registry

        registry = get_default_capability_registry()  # canonical accessor (#6828)
        agents = []
        for profile in registry.get_all().values():
            agents.append(
                {
                    "id": profile.agent_id,
                    "name": profile.agent_id.replace("_", " ").title(),
                    "type": _ORCH_TYPE_MAP.get(profile.agent_type, "worker"),
                    "status": profile.availability_status,
                    # #17514: the registry counts no tasks, so its success_rate is a starting
                    # default until tasks run; activity fields are not reported (None).
                }
            )
        return agents
    except Exception as exc:
        logger.debug("Fallback agent registry unavailable: %s", exc)
        return []


# -- Endpoints -------------------------------------------------------------


@router.get(
    "/org",
    response_model=List[OrgNodeResponse],
    tags=["agent-org"],
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_org_tree",
    error_code_prefix="AGENT_ORG",
)
async def get_org_tree(
    session: AsyncSession = Depends(get_db_session),
    visibility: AgentVisibility = Depends(get_agent_visibility),
) -> List[Dict[str, Any]]:
    """
    Return the full org tree from root agents (#1405).

    Each node contains nested children recursively.
    """
    svc = AgentOrgService(session)
    return await svc.get_org_tree(can_see=visibility.can_see)


@router.get(
    "/status",
    response_model=AgentStatusListResponse,
    tags=["agent-org"],
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_agents_status",
    error_code_prefix="AGENT_ORG",
)
async def get_agents_status(
    session: Optional[AsyncSession] = Depends(get_optional_db_session),
    visibility: AgentVisibility = Depends(get_agent_visibility),
) -> AgentStatusListResponse:
    """Return all registered agents with runtime status (#10502, #10511).

    Uses the Postgres-backed ``AgentOrgService`` when a session is available,
    with a defensive fallback to the in-memory ``AgentCapabilityRegistry`` populated from
    ``DEFAULT_AGENT_CONFIGS`` so the Home dashboard "Agent Activity Monitor"
    returns 200 instead of 503.
    """
    if session is not None:
        svc = AgentOrgService(session)
        agents = await svc.get_agent_statuses(can_see=visibility.can_see)
    else:
        # The in-memory registry holds platform agents only (no company), which every
        # signed-in caller may see (#19246), so this fallback needs no tenant filter.
        logger.debug("PG unavailable — returning in-memory agents for /agents/status (#10511)")
        fallback = _fallback_agents_from_registry()
        feeds = await get_agent_feeds([a["id"] for a in fallback])  # #21270: same feed as the PG path
        agents = [with_feed(a, feeds[a["id"]]) for a in fallback]

    items = [AgentStatusItem(**a) for a in agents]
    return AgentStatusListResponse(agents=items, total=len(items))


@router.get(
    "/{agent_id}/chain",
    response_model=ChainOfCommandResponse,
    tags=["agent-org"],
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_chain_of_command",
    error_code_prefix="AGENT_ORG",
)
async def get_chain_of_command(
    agent_id: str,
    session: AsyncSession = Depends(get_db_session),
    visibility: AgentVisibility = Depends(get_agent_visibility),
) -> ChainOfCommandResponse:
    """
    Return chain of command from agent_id up to org root (#1405).

    First entry is the agent itself; last is the root manager.
    """
    companies = await agent_companies(session)
    require_agents(visibility, companies, [agent_id])
    svc = AgentOrgService(session)
    try:
        chain = await svc.get_chain_of_command(agent_id)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Request failed")
    chain = [item for item in chain if _visible(visibility, companies, item["agent_id"])]
    return ChainOfCommandResponse(chain=[AgentSummary(**item) for item in chain])


@router.get(
    "/{agent_id}/reports",
    response_model=List[AgentSummary],
    tags=["agent-org"],
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_direct_reports",
    error_code_prefix="AGENT_ORG",
)
async def get_direct_reports(
    agent_id: str,
    session: AsyncSession = Depends(get_db_session),
    visibility: AgentVisibility = Depends(get_agent_visibility),
) -> List[Dict[str, Any]]:
    """Return agents that directly report to agent_id (#1405)."""
    companies = await agent_companies(session)
    require_agents(visibility, companies, [agent_id])
    reports = await AgentOrgService(session).get_direct_reports(agent_id)
    return [r for r in reports if _visible(visibility, companies, r["agent_id"])]


@router.patch(
    "/{agent_id}/org",
    response_model=AgentSummary,
    tags=["agent-org"],
    # #15794: this writes ``reports_to``, and a reporting line is an
    # authority-granting edge once the hierarchy gates card edits (#15765) —
    # the new manager gains edit rights over the moved subject. This route
    # carried NO caller identity at all, so the gate on
    # ``PUT /llc/reporting-lines/...`` protected one of two paths to the same
    # write and this was the easier one to reach. A permission whose bypass
    # ships beside it is not a permission.
    # The gate is bound as a parameter rather than listed here, so its return
    # value — the caller's resolved TenantContext — reaches the handler. It is
    # still a declared dependency in the Dependant tree either way; what the
    # parameter form adds is that the company used for scoping comes from the
    # authenticated context and can never come from the request body.
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="update_agent_org",
    error_code_prefix="AGENT_ORG",
)
async def update_agent_org(
    agent_id: str,
    body: UpdateOrgRequest,
    # Declared before the session so the authority check is resolved first — and
    # the gate no longer opens one of its own on the way to a refusal either.
    # #15805 split the permission decision out of tenant resolution, so
    # `require_reporting_line_write` reaches `get_db_session` only for a caller
    # it has already admitted.
    #
    # An earlier version of this comment asserted that property before anything
    # established it — flagged in review on #15804 — and it was wrong in the
    # direction that matters. What makes it true now is
    # `_tenant_context_for_reporting_line_write`, whose parameter order gates the
    # context, and the session-counting tests in
    # `api/user_management/dependencies_test.py` that measure the effect rather
    # than the wiring.
    context: TenantContext = Depends(require_reporting_line_write),
    session: AsyncSession = Depends(get_db_session),
) -> AgentSummary:
    """
    Update reporting line, role, or title for an agent (#1405).

    Returns 400 if the new reporting line would create a cycle.
    Returns 404 if the agent is not registered in the org hierarchy.
    """
    svc = AgentOrgService(session)
    try:
        node = await svc.update_reporting_line(
            agent_id=agent_id,
            new_manager_id=body.reports_to,
            org_role=body.org_role,
            title=body.title,
            capabilities=body.capabilities,
            # From the authenticated context, never the body (#15794).
            company_id=context.org_id,
        )
    except ValueError as exc:
        detail = str(exc)
        if "cycle" in detail:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=detail,
            )
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=detail)
    return AgentSummary(
        agent_id=node.agent_id,
        name=node.name,
        org_role=node.org_role,
        title=node.title,
    )


@router.put(
    "/{agent_id}/org",
    response_model=AgentSummary,
    tags=["agent-org"],
    status_code=status.HTTP_200_OK,
    # #15794: same reasoning as the PATCH above — this upserts ``reports_to``.
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="upsert_agent_org",
    error_code_prefix="AGENT_ORG",
)
async def upsert_agent_org(
    agent_id: str,
    body: UpsertOrgRequest,
    # Declared before the session so the authority check is resolved first — and
    # the gate no longer opens one of its own on the way to a refusal either.
    # #15805 split the permission decision out of tenant resolution, so
    # `require_reporting_line_write` reaches `get_db_session` only for a caller
    # it has already admitted.
    #
    # An earlier version of this comment asserted that property before anything
    # established it — flagged in review on #15804 — and it was wrong in the
    # direction that matters. What makes it true now is
    # `_tenant_context_for_reporting_line_write`, whose parameter order gates the
    # context, and the session-counting tests in
    # `api/user_management/dependencies_test.py` that measure the effect rather
    # than the wiring.
    context: TenantContext = Depends(require_reporting_line_write),
    session: AsyncSession = Depends(get_db_session),
) -> AgentSummary:
    """
    Register or update an agent in the org hierarchy (#1405).

    Creates the record if it does not exist.
    """
    svc = AgentOrgService(session)
    # #15794 (CWE-204): a tenant failure must answer 404, the same as the PATCH
    # route, or the two outcomes are distinguishable by status alone. Without
    # this the ValueError reaches the SERVER_ERROR decorator as a 500 while an
    # agent that does not exist is created and returns 200 — so an authorised
    # caller can tell "exists in a company you cannot see" from "does not
    # exist", which is exactly what phrasing the message as "not found" was
    # meant to prevent. Saying "not found" while the status says "server error"
    # leaks the same fact through a different channel.
    try:
        node = await svc.upsert_node(
            agent_id=agent_id,
            name=body.name,
            org_role=body.org_role,
            reports_to=body.reports_to,
            # From the authenticated context, never the body (#15794).
            company_id=context.org_id,
            title=body.title,
            capabilities=body.capabilities,
            created_by_user_id=context.user_id,
        )
    except HireApprovalRequiredError as exc:
        # Updating an existing node's reporting line stays allowed; only a new node is a hire (#8214).
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    return AgentSummary(
        agent_id=node.agent_id,
        name=node.name,
        org_role=node.org_role,
        title=node.title,
    )


@router.get(
    "/{agent_id}/org/role-defaults",
    response_model=Dict[str, Any],
    tags=["agent-org"],
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_role_defaults",
    error_code_prefix="AGENT_ORG",
)
async def get_role_defaults(
    agent_id: str,
    role: str,
    session: AsyncSession = Depends(get_db_session),
) -> Dict[str, Any]:
    """Return default permission set for the given org role (#1405)."""
    svc = AgentOrgService(session)
    return svc.get_role_defaults(role)


def _visible(visibility: AgentVisibility, companies: Dict[str, Any], agent_id: str) -> bool:
    """True when agent_id is in the caller's view (#19246)."""
    return visibility.is_platform_admin or (agent_id in companies and visibility.can_see(companies[agent_id]))


def _visible_ids(visibility: AgentVisibility, companies: Dict[str, Any]) -> Optional[List[str]]:
    """The agent ids in the caller's view, or None for a platform admin (no filter) (#19246)."""
    if visibility.is_platform_admin:
        return None
    return [agent_id for agent_id, company in companies.items() if visibility.can_see(company)]


async def _require_delegation_actable(session: AsyncSession, visibility: AgentVisibility, delegation_id: str):
    """404 unless the caller may act on both agents of the delegation (#19246).

    Returns the delegation for a non-admin caller (already loaded), None for an admin.
    """
    if visibility.is_platform_admin:
        return None
    try:
        delegation = await DelegationService(session).get_delegation(delegation_id)
    except ValueError:
        delegation = None
    if delegation is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Request failed")
    agents = [delegation.delegator_id, delegation.assignee_id]
    require_agents(visibility, await agent_companies(session), agents, act=True)
    return delegation


def _delegation_to_response(d) -> DelegationResponse:
    """Convert TaskDelegation ORM row to response (#1753)."""
    return DelegationResponse(
        id=str(d.id),
        delegator_id=d.delegator_id,
        assignee_id=d.assignee_id,
        task_description=d.task_description,
        status=d.status,
        escalated_to=d.escalated_to,
        created_at=d.created_at.isoformat() if d.created_at else None,
    )


# -- Delegation endpoints (#1753) ----------------------------------------


@router.post(
    "/{manager_id}/delegate",
    response_model=DelegationResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["agent-delegation"],
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="delegate_task",
    error_code_prefix="AGENT_ORG",
)
async def delegate_task(
    manager_id: str,
    body: AgentDelegateRequest,
    session: AsyncSession = Depends(get_db_session),
    visibility: AgentVisibility = Depends(get_agent_visibility),
) -> DelegationResponse:
    """
    Assign a task from a manager to one of its direct reports (#1753).

    Validates reporting relationship and delegation permission.
    """
    require_agents(visibility, await agent_companies(session), [manager_id, body.assignee_id], act=True)
    svc = DelegationService(session)
    try:
        delegation = await svc.delegate_task(
            delegator_id=manager_id,
            assignee_id=body.assignee_id,
            task_description=body.task_description,
            context=body.context,
        )
    except ValueError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Request failed")
    return _delegation_to_response(delegation)


@router.post(
    "/delegations/{delegation_id}/escalate",
    response_model=DelegationResponse,
    tags=["agent-delegation"],
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="escalate_delegation",
    error_code_prefix="AGENT_ORG",
)
async def escalate_delegation(
    delegation_id: str,
    session: AsyncSession = Depends(get_db_session),
    visibility: AgentVisibility = Depends(get_agent_visibility),
) -> DelegationResponse:
    """
    Escalate a stuck/failed delegation up the chain of command (#1753).
    """
    delegation = await _require_delegation_actable(session, visibility, delegation_id)
    svc = DelegationService(session)
    try:
        if delegation is not None:  # the escalation target must be in reach too (#19246)
            target = await svc.escalation_target(delegation)
            require_agents(visibility, await agent_companies(session), [target], act=True)
        delegation = await svc.escalate_task(delegation_id)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Request failed")
    return _delegation_to_response(delegation)


@router.patch(
    "/delegations/{delegation_id}/status",
    response_model=DelegationResponse,
    tags=["agent-delegation"],
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="update_delegation_status",
    error_code_prefix="AGENT_ORG",
)
async def update_delegation_status(
    delegation_id: str,
    body: DelegationStatusUpdate,
    session: AsyncSession = Depends(get_db_session),
    visibility: AgentVisibility = Depends(get_agent_visibility),
) -> DelegationResponse:
    """Update the status of a delegated task (#1753)."""
    await _require_delegation_actable(session, visibility, delegation_id)
    svc = DelegationService(session)
    try:
        delegation = await svc.update_status(delegation_id, body.status, body.result)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Request failed")
    return _delegation_to_response(delegation)


@router.get(
    "/{agent_id}/activity",
    response_model=Dict[str, Any],
    tags=["agent-delegation"],
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_delegation_activity",
    error_code_prefix="AGENT_ORG",
)
async def get_delegation_activity(
    agent_id: str,
    session: AsyncSession = Depends(get_db_session),
    visibility: AgentVisibility = Depends(get_agent_visibility),
) -> Dict[str, Any]:
    """Aggregate delegation activity for a manager (#1753)."""
    companies = await agent_companies(session)
    require_agents(visibility, companies, [agent_id])
    svc = DelegationService(session)
    return await svc.get_activity_summary(agent_id, assignees=_visible_ids(visibility, companies))


@router.get(
    "/{agent_id}/delegations",
    response_model=List[DelegationResponse],
    tags=["agent-delegation"],
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="list_agent_delegations",
    error_code_prefix="AGENT_ORG",
)
async def list_agent_delegations(
    agent_id: str,
    role: str = Query(
        default="delegator",
        description="Filter by 'delegator' or 'assignee'",
    ),
    delegation_status: str | None = Query(default=None, alias="status", description="Filter by status"),
    limit: int = Query(default=50, ge=1, le=200),
    session: AsyncSession = Depends(get_db_session),
    visibility: AgentVisibility = Depends(get_agent_visibility),
) -> List[DelegationResponse]:
    """List delegations for an agent as delegator or assignee (#1753)."""
    companies = await agent_companies(session)
    require_agents(visibility, companies, [agent_id])
    svc = DelegationService(session)
    delegations = await svc.list_delegations(
        agent_id=agent_id,
        role=role,
        status_filter=delegation_status,
        limit=limit,
        counterparts=_visible_ids(visibility, companies),
    )
    return [_delegation_to_response(d) for d in delegations]
