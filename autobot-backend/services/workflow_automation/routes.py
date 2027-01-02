# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Workflow Automation Routes Module

FastAPI endpoints for workflow automation.
"""

from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, WebSocket

from auth_middleware import get_current_user
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.singleton_factory import lazy_singleton
from chat_command_gate import refuse_command
from constants.error_constants import ERR_WORKFLOW_NOT_FOUND
from services.notification_service import NotificationConfig
from services.workflow_versioning import VersionStoreUnavailable

from . import response_models as rm
from .approval_support import execute_approval_outcome, validate_approval_request
from .command_step import require_command_permission
from .manager import WorkflowAutomationManager
from .models import (
    AutomatedWorkflowRequest,
    AutomationMode,
    NotificationConfigRequest,
    PlanApprovalMode,
    PlanApprovalResponse,
    PlanPresentationRequest,
    StepNotAwaitingApproval,
    WorkflowControlRequest,
    WorkflowStartRequest,
    WorkflowStep,
)
from .persistence import load_notification_config, save_notification_config
from .read_routes import router as read_router
from .version_routes import router as version_router
from .versioning import (
    NOTIFICATION_NOTE,
    definition_snapshot,
    hold_workflow_lock,
    hydrate_notification_config,
    record_version,
)
from .workflow_ownership import caller_id, find_workflow
from .ws_endpoint import serve_workflow_socket

logger = get_logger(__name__)

router = APIRouter(tags=["workflow_automation"])
router.include_router(read_router)

get_workflow_manager = lazy_singleton(WorkflowAutomationManager)
router.include_router(version_router)  # #20711: workflow version list / diff / restore


@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="create_workflow",
    error_code_prefix="WORKFLOW_AUTOMATION",
)
@router.post("/create_workflow", response_model=rm.WorkflowCreatedResponse, responses=rm.CREATE_ERRORS)
async def create_workflow(
    request: AutomatedWorkflowRequest,
    current_user: dict = Depends(get_current_user),
):
    """Create new automated workflow"""
    require_command_permission(current_user)  # #19807: its steps run shell commands
    try:
        workflow_steps = [
            WorkflowStep(
                step_id=f"step_{i+1}",
                command=step.command,
                description=step.description,
                explanation=step.explanation,
                requires_confirmation=True,  # #19807: the creator cannot remove the human gate from a command step
                risk_level=step.risk_level,
                dependencies=step.dependencies,
            )
            for i, step in enumerate(request.steps)
        ]

        automation_mode = AutomationMode(request.automation_mode)

        workflow_id = await get_workflow_manager().create_automated_workflow(
            name=request.name,
            description=request.description or "",
            steps=workflow_steps,
            session_id=request.session_id,
            automation_mode=automation_mode,
            owner_id=caller_id(current_user),
        )

        return {
            "success": True,
            "workflow_id": workflow_id,
            "message": f"Workflow '{request.name}' created successfully",
        }

    except Exception as e:
        logger.error("Failed to create workflow: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="start_workflow",
    error_code_prefix="WORKFLOW_AUTOMATION",
)
@router.post("/start_workflow/{workflow_id}", response_model=rm.WorkflowActionResponse, responses=rm.START_ERRORS)
async def start_workflow(
    workflow_id: str,
    request: WorkflowStartRequest | None = None,
    current_user: dict = Depends(get_current_user),
):
    """Start executing automated workflow.

    Accepts an optional ``provider_credentials`` map (GH#9037) so each run can
    bring its own per-provider API keys. The credentials are scoped to the
    current async task via ``inject_runtime_credentials`` — they override the
    stored/global provider config for this invocation only, are never
    persisted, and are redacted from all logs.
    """
    injected_credentials = bool(request and request.provider_credentials)
    if injected_credentials:
        from llm_shared.run_credential_loader import inject_runtime_credentials

        inject_runtime_credentials(request.provider_credentials)

    try:
        _find_workflow(workflow_id, current_user)  # #17014: owner or admin only
        success = await get_workflow_manager().start_workflow_execution(workflow_id)

        if success:
            return {
                "success": True,
                "message": f"Workflow {workflow_id} started successfully",
            }
        else:
            raise HTTPException(status_code=404, detail=ERR_WORKFLOW_NOT_FOUND)

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to start workflow: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")
    finally:
        # Clear the per-run credential context so keys never leak into a
        # later request that reuses this async task (GH#9037).
        if injected_credentials:
            from llm_shared.run_credentials import set_run_credentials

            set_run_credentials(None)


@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="control_workflow",
    error_code_prefix="WORKFLOW_AUTOMATION",
)
@router.post("/control_workflow", response_model=rm.WorkflowActionResponse, responses=rm.CONTROL_ERRORS)
async def control_workflow(
    request: WorkflowControlRequest,
    current_user: dict = Depends(get_current_user),
):
    """Control workflow execution (pause, resume, cancel, approve, skip)"""
    try:
        # #17014: this route authenticated and stopped there, so any signed-in user
        # could pause, cancel or approve another user's workflow. 404 before 403 is
        # deliberate: it matches the pre-existing lookup and leaks no more than the
        # unauthenticated-user case already did.
        _find_workflow(request.workflow_id, current_user)
        success = await get_workflow_manager().handle_workflow_control(request)

        if success:
            return {
                "success": True,
                "message": (f"Workflow control action '{request.action}' executed successfully"),
            }
        else:
            raise HTTPException(status_code=404, detail="Workflow not found or action failed")

    except StepNotAwaitingApproval as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except HTTPException:
        # #17014: without this the 403 below -- and the 404 above, already -- left as
        # a 500. An ownership refusal that surfaces as "Internal server error" is
        # indistinguishable from a bug, and no test can assert it.
        raise
    except Exception as e:
        logger.error("Failed to control workflow: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error") from e


@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_workflow_status",
    error_code_prefix="WORKFLOW_AUTOMATION",
)
@router.get(
    "/workflow_status/{workflow_id}",
    response_model=rm.AutomationWorkflowStatusResponse,
    responses=rm.STATUS_ERRORS,
)
async def get_workflow_status(workflow_id: str, current_user: dict = Depends(get_current_user)):
    """Get current workflow status"""
    try:
        _find_workflow(workflow_id, current_user)  # #17014: owner or admin only
        status = get_workflow_manager().get_workflow_status(workflow_id)

        if status:
            return {"success": True, "workflow": status}
        else:
            raise HTTPException(status_code=404, detail=ERR_WORKFLOW_NOT_FOUND)

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to get workflow status: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="create_workflow_from_chat",
    error_code_prefix="WORKFLOW_AUTOMATION",
)
@router.post("/create_from_chat")
async def create_workflow_from_chat(request: dict, current_user: dict = Depends(get_current_user)):
    """
    Create workflow from natural language chat request.

    Issue #390: Now presents plan for approval instead of auto-starting.
    #13809: that is now the default; auto-start must be asked for explicitly.
    """
    require_command_permission(current_user)  # #19807: its steps run shell commands
    refuse_command(request.get("user_request"))  # #24482
    try:
        user_request = request.get("user_request", "")
        session_id = request.get("session_id", "")
        # #13809 (owner ruling 2026-10-03, recorded on the issue): the plan's
        # commands are now LLM-authored from the user's text, so the default is to
        # present the plan for approval and start nothing. The #390 default
        # (auto_start=True, require_approval=False) was set when every step was an
        # echo. The frontend's only caller already sends requireApproval=true, so
        # this removes a server/client divergence. Each step also requires
        # confirmation on its own (manager._steps_from_plan), whatever is passed here.
        auto_start = request.get("auto_start", False)
        require_approval = request.get("require_approval", True)
        approval_mode = request.get("approval_mode", "full_plan")

        if not user_request or not session_id:
            raise HTTPException(status_code=400, detail="user_request and session_id are required")

        workflow_id = await get_workflow_manager().create_workflow_from_chat_request(
            user_request, session_id, owner_id=caller_id(current_user)
        )

        if workflow_id:
            # Issue #390: Support both modes for backward compatibility
            if require_approval and not auto_start:
                # New behavior: Present plan for approval before execution
                plan_approval = await get_workflow_manager().present_plan_for_approval(
                    workflow_id, PlanApprovalMode(approval_mode)
                )

                return {
                    "success": True,
                    "workflow_id": workflow_id,
                    "message": "Workflow plan presented for approval",
                    "status": "awaiting_approval",
                    "plan": (plan_approval.to_presentation_dict() if plan_approval else None),
                }
            else:
                # Started only when the caller opted out of plan approval (#13809);
                # each step still waits for confirmation before it runs.
                await get_workflow_manager().start_workflow_execution(workflow_id)
                return {
                    "success": True,
                    "workflow_id": workflow_id,
                    "message": "Workflow created and started from chat request",
                    "status": "executing",
                }
        else:
            return {
                "success": False,
                "message": "Could not create workflow from chat request",
            }

    except HTTPException:
        raise  # the 400 above is a client error, not a 500
    except Exception as e:
        logger.error("Failed to create workflow from chat: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


# =========================================================================
# Issue #390: Plan Approval Endpoints
# =========================================================================


@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="present_plan",
    error_code_prefix="WORKFLOW_AUTOMATION",
)
@router.post("/present_plan/{workflow_id}")
async def present_plan(
    workflow_id: str,
    request: PlanPresentationRequest = None,
    current_user: dict = Depends(get_current_user),
):
    """
    Present workflow plan to user for approval.

    Issue #390: Show plan before execution starts.
    """
    try:
        _find_workflow(workflow_id, current_user)  # #17014: owner or admin only
        approval_mode = PlanApprovalMode.FULL_PLAN_APPROVAL
        timeout_seconds = 300

        if request:
            approval_mode = PlanApprovalMode(request.approval_mode)
            timeout_seconds = request.timeout_seconds

        plan_approval = await get_workflow_manager().present_plan_for_approval(
            workflow_id, approval_mode, timeout_seconds
        )

        if plan_approval:
            return {
                "success": True,
                "workflow_id": workflow_id,
                "status": "awaiting_approval",
                "plan": plan_approval.to_presentation_dict(),
            }
        else:
            raise HTTPException(status_code=404, detail=ERR_WORKFLOW_NOT_FOUND)

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to present plan: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="approve_plan",
    error_code_prefix="WORKFLOW_AUTOMATION",
)
@router.post("/approve_plan")
async def approve_plan(
    request: PlanApprovalResponse,
    current_user: dict = Depends(get_current_user),
):
    """
    Handle user's approval/rejection of workflow plan.

    Issue #390: Process plan approval before execution.

    #17014: authorization is the workflow's recorded owner or an admin. It was
    previously described as "session_id matches the workflow", which the client
    supplies -- so it authorised whoever asked, and deferred the real check to an
    API gateway that does not perform it.
    """
    try:
        _find_workflow(request.workflow_id, current_user)
        # Issue #390: verify the workflow exists and has a pending approval.
        validate_approval_request(get_workflow_manager(), request.workflow_id)

        success = get_workflow_manager().handle_plan_approval_response(
            workflow_id=request.workflow_id,
            approved=request.approved,
            modifications=request.modifications,
            reason=request.reason,
        )

        if not success:
            raise HTTPException(status_code=400, detail="Failed to process approval response")

        return await execute_approval_outcome(get_workflow_manager(), request)

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to process plan approval: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_pending_approval",
    error_code_prefix="WORKFLOW_AUTOMATION",
)
@router.get("/pending_approval/{workflow_id}")
async def get_pending_approval(workflow_id: str, current_user: dict = Depends(get_current_user)):
    """
    Get pending plan approval status for a workflow.

    Issue #390: Check if plan is awaiting approval.
    """
    try:
        _find_workflow(workflow_id, current_user)  # #17014: owner or admin only
        approval = get_workflow_manager().get_pending_approval(workflow_id)

        if approval:
            return {
                "success": True,
                "workflow_id": workflow_id,
                "has_pending_approval": True,
                "approval": approval.to_presentation_dict(),
            }
        else:
            return {
                "success": True,
                "workflow_id": workflow_id,
                "has_pending_approval": False,
                "approval": None,
            }

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to get pending approval: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


# =========================================================================
# Issue #3139: Per-Workflow Notification Configuration
# =========================================================================


def _find_workflow(workflow_id: str, current_user: dict = None):
    """Look up a workflow, ownership-checked. See ``workflow_ownership`` (#17014)."""
    return find_workflow(get_workflow_manager(), workflow_id, current_user)


@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_notification_config",
    error_code_prefix="WORKFLOW_AUTOMATION",
)
@router.get("/notification_config/{workflow_id}")
async def get_notification_config(
    workflow_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Return the notification configuration for a workflow (#3139, #3166)."""
    try:
        wf = _find_workflow(workflow_id, current_user)
        await hydrate_notification_config(wf, load_notification_config)  # under the workflow lock (#20711)
        config_dict = None
        if wf.notification_config is not None:
            config_dict = asdict(wf.notification_config)
        return {
            "success": True,
            "workflow_id": workflow_id,
            "notification_config": config_dict,
        }
    except HTTPException:
        raise
    except VersionStoreUnavailable:
        raise HTTPException(status_code=503, detail="Notification routing is unavailable")
    except Exception as e:
        logger.error("Failed to get notification config: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


def _notification_config_from(
    request: NotificationConfigRequest, workflow_id: str, current_user: dict
) -> NotificationConfig | None:
    """The config a notification-config request asks for; ``None`` when it is disabled."""
    if not request.enabled:
        return None
    return NotificationConfig(
        workflow_id=workflow_id,
        user_id=current_user.get("user_id", current_user.get("sub", "")),
        channels=request.channels,
        templates=request.templates,
        email_recipients=request.email_recipients,
        slack_webhook_url=request.slack_webhook_url,
        webhook_url=request.webhook_url,
    )


async def _restore_previous_routing(wf) -> None:
    """Best effort: a write whose reply was lost may have landed, so put the live routing back (logged on failure)."""
    try:
        await save_notification_config(wf.workflow_id, wf.notification_config, strict=True)
    except Exception:
        logger.error("Could not restore the previous notification routing of %s", wf.workflow_id, exc_info=True)


async def _apply_notification_edit(workflow_id: str, request: NotificationConfigRequest, current_user: dict):
    """Set, persist and version a workflow's notification config under its lock; returns the workflow."""
    wf = _find_workflow(workflow_id, current_user)
    async with hold_workflow_lock(workflow_id):  # serialised with a version restore (#20711)
        config = _notification_config_from(request, workflow_id, current_user)
        try:  # the routing must be durable before the live config changes or a version records it (#20711)
            await save_notification_config(workflow_id, config, strict=True)
        except Exception:
            logger.warning("Notification routing not persisted for %s", workflow_id, exc_info=True)
            await _restore_previous_routing(wf)
            raise HTTPException(status_code=503, detail="Notification routing could not be saved")
        wf.notification_config = config
        definition = definition_snapshot(wf)  # this edit's own definition, taken with no await since the write
        await record_version(wf, NOTIFICATION_NOTE, definition)  # #20711: every edit saves a version
    return wf


@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="update_notification_config",
    error_code_prefix="WORKFLOW_AUTOMATION",
)
@router.put("/notification_config/{workflow_id}")
async def update_notification_config(
    workflow_id: str,
    request: NotificationConfigRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Create or update the notification configuration for a workflow (#3139, #3166).

    When ``enabled`` is false the config is removed entirely so the
    executor skips notification delivery.  The config is persisted to
    Redis so it survives a backend restart.
    """
    try:
        wf = await _apply_notification_edit(workflow_id, request, current_user)
        config_dict = asdict(wf.notification_config) if wf.notification_config is not None else None
        return {
            "success": True,
            "workflow_id": workflow_id,
            "notification_config": config_dict,
            "message": "Notification configuration updated",
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to update notification config: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


# =========================================================================
# Issue #1380: State Machine Inspection
# =========================================================================


@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_workflow_state",
    error_code_prefix="WORKFLOW_AUTOMATION",
)
@router.get("/workflow_state/{workflow_id}")
async def get_workflow_state(
    workflow_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Return the state-machine state for a workflow (#1380)."""
    try:
        _find_workflow(workflow_id, current_user)  # #17014: owner or admin only
        sm = get_workflow_manager().executor.state_machine
        state = await sm.load(workflow_id)
        if state:
            return {"success": True, "state": state.model_dump()}
        raise HTTPException(status_code=404, detail="Workflow state not found")
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to get workflow state: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


# WebSocket endpoint for real-time workflow communication
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="workflow_websocket",
    error_code_prefix="WORKFLOW_AUTOMATION",
)
@router.websocket("/workflow_ws/{session_id}")
async def workflow_websocket(websocket: WebSocket, session_id: str) -> None:
    """Real-time workflow communication: authenticated and owner-scoped in ``ws_endpoint`` (#17009)."""
    await serve_workflow_socket(websocket, session_id, get_workflow_manager())
