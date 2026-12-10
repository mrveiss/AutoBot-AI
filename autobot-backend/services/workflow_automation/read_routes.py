# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Read routes the frontend's workflow widgets need, served from the manager (#19806).

``/api/workflow`` read routes consult a module dict nothing writes, so they 404 for every real
workflow. These two routes read the manager's in-memory ``ActiveWorkflow`` instead, with the
same owner-or-admin check as the rest of this package (#17014). The ``/active_workflows`` and
``/completed_workflows`` listings live here too, scoped the same way: before #19806 they
returned every user's workflows to any signed-in caller. Detail is ``/workflow_status/{id}``;
approve and cancel are ``/control_workflow`` (``approve_step`` / ``cancel``).

Response models are the ones the legacy routes declare (``api.schemas_workflows``), so the
frontend repoint is a URL change plus the field notes on each route.
"""

from fastapi import APIRouter, Depends, HTTPException

from api.schemas_workflows import PendingApprovalStep, WorkflowPendingApprovalsResponse, WorkflowStatusResponse
from auth_middleware import get_current_user
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger

from . import response_models as rm
from .models import ActiveWorkflow, WorkflowStep, WorkflowStepStatus
from .workflow_ownership import find_workflow, is_owner_or_admin

logger = get_logger(__name__)

router = APIRouter(tags=["workflow_automation"])

_DONE = (WorkflowStepStatus.COMPLETED, WorkflowStepStatus.SKIPPED)


def _step_info(step: WorkflowStep) -> dict:
    """A step as the status dict reports it, plus the ``agent_type`` the widgets read."""
    return {**step.to_status_dict(), "agent_type": step.step_type}


def workflow_state(workflow: ActiveWorkflow) -> str:
    """One word for where *workflow* is; the first matching rule wins."""
    if workflow.is_cancelled:
        return "cancelled"
    if any(s.status == WorkflowStepStatus.FAILED for s in workflow.steps):
        return "failed"
    if workflow.completed_at:
        return "completed"
    if workflow.is_paused:
        return "paused"
    if any(s.status == WorkflowStepStatus.WAITING_APPROVAL for s in workflow.steps):
        return "waiting_approval"
    return "running" if workflow.started_at else "pending"


def build_progress(workflow: ActiveWorkflow) -> dict:
    """Progress in the shape ``WorkflowStatusResponse`` declares.

    ``current_step`` is ``ActiveWorkflow.current_step_number``: 1-based, the automation convention;
    the legacy API's 0-based value is not used (#22457). The executor moves the index past the
    last step when the workflow ends, so ``current_step`` is bounded by ``total_steps`` (a
    finished three-step workflow is step 3 of 3, an empty one 0 of 0). ``progress`` is the
    fraction of steps completed or skipped, so it does not move until a step finishes.
    """
    total = len(workflow.steps)
    done = sum(1 for s in workflow.steps if s.status in _DONE)
    index = workflow.current_step_index
    current = workflow.steps[index] if 0 <= index < total else None
    remaining = sum(s.estimated_duration for s in workflow.steps if s.status not in _DONE)
    return {
        "success": True,
        "workflow_id": workflow.workflow_id,
        "status": workflow_state(workflow),
        "current_step": workflow.current_step_number,
        "total_steps": total,
        "progress": done / total if total else 0.0,
        "current_step_info": _step_info(current) if current else None,
        "estimated_remaining": f"{remaining:.0f}s",
    }


def build_pending_approvals(workflow: ActiveWorkflow) -> dict:
    """The steps parked in ``waiting_approval``, as ``PendingApprovalStep`` rows."""
    pending = [
        PendingApprovalStep(
            step_id=s.step_id,
            description=s.description,
            agent_type=s.step_type,
            action=s.command,
            context={"explanation": s.explanation, "risk_level": s.risk_level},
        )
        for s in workflow.steps
        if s.status == WorkflowStepStatus.WAITING_APPROVAL
    ]
    return {"success": True, "workflow_id": workflow.workflow_id, "pending_approvals": pending}


def _manager():
    from . import routes  # late: routes includes this router, and tests patch its manager

    return routes.get_workflow_manager()


def _lookup(workflow_id: str, user: dict) -> ActiveWorkflow:
    return find_workflow(_manager(), workflow_id, user)


@router.get("/workflow_progress/{workflow_id}", response_model=WorkflowStatusResponse, responses=rm.STATUS_ERRORS)
async def get_workflow_progress(workflow_id: str, current_user: dict = Depends(get_current_user)):
    """Status with progress and the current step; owner or admin only (#17014)."""
    try:
        return build_progress(_lookup(workflow_id, current_user))
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to build workflow progress: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error") from e


@router.get(
    "/step_approvals/{workflow_id}",
    response_model=WorkflowPendingApprovalsResponse,
    responses=rm.STATUS_ERRORS,
)
async def get_step_approvals(workflow_id: str, current_user: dict = Depends(get_current_user)):
    """Steps waiting for approval. Plan approval is ``/pending_approval/{id}``; this is per step."""
    try:
        return build_pending_approvals(_lookup(workflow_id, current_user))
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to list step approvals: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error") from e


@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_active_workflows",
    error_code_prefix="WORKFLOW_AUTOMATION",
)
@router.get("/active_workflows", response_model=rm.AutomationWorkflowListResponse, responses=rm.LIST_ERRORS)
async def get_active_workflows(current_user: dict = Depends(get_current_user)):
    """Active workflows the caller may read: their own, or every one for an admin (#17014)."""
    try:
        active = _manager().active_workflows.values()
        workflows = [w.to_status_dict() for w in active if is_owner_or_admin(w, current_user)]
        return {"success": True, "workflows": workflows, "count": len(workflows)}
    except Exception as e:
        logger.error("Failed to get active workflows: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error") from e


@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_completed_workflows",
    error_code_prefix="WORKFLOW_AUTOMATION",
)
@router.get("/completed_workflows", response_model=rm.AutomationWorkflowListResponse, responses=rm.LIST_ERRORS)
async def get_completed_workflows(current_user: dict = Depends(get_current_user)):
    """Completed workflow history the caller may read (#1367, #17014)."""
    try:
        workflows = _manager().get_completed_workflows(current_user)
        return {"success": True, "workflows": workflows, "count": len(workflows)}
    except Exception as e:
        logger.error("Failed to get completed workflows: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error") from e
