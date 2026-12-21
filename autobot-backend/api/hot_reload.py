# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Hot Reload API Endpoints
Provides REST endpoints for hot reloading chat workflow modules during development
"""

from fastapi import APIRouter, Depends, HTTPException, Request

from api.schemas_common import DataResponse
from api.schemas_system import HotReloadStatusData, ReloadRequest, ReloadResponse
from api.system_health import ComponentHealth, register_health_probe
from auth_middleware import check_admin_permission
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.error_utils import safe_http_detail
from autobot_shared.logging_manager import get_logger
from services.backend_restart import BackendRestartUnavailable
from type_defs.common import Metadata

logger = get_logger(__name__)

# Initialize router
router = APIRouter(
    tags=["hot-reload", "development"],
    dependencies=[Depends(check_admin_permission)],
)


@router.post("/chat-workflow", response_model=ReloadResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="reload_chat_workflow",
    error_code_prefix="HOT_RELOAD",
)
async def reload_chat_workflow():
    """
    Pick up changed chat workflow modules: schedules a backend restart (#22946), so every worker loads them once
    """
    try:
        # Import hot reload manager (lazy import to avoid circular dependencies)
        from utils.hot_reload_manager import hot_reload_manager

        logger.info("Hot reload request: chat workflow modules")
        tickets = await hot_reload_manager.reload_chat_workflow()
        results = {module: True for module in tickets}
        scheduled = [t for t in tickets.values() if t.scheduled]
        if scheduled:
            message = f"Backend {scheduled[0].describe()} for {len(tickets)} chat workflow module(s)"
        elif tickets:
            message = (
                f"A backend {next(iter(tickets.values())).describe()}; {len(tickets)} chat workflow module(s) covered"
            )
        else:
            message = "Nothing scheduled: no chat workflow module is registered"
        return ReloadResponse(
            success=bool(tickets),
            message=message,
            results=results,
            reloaded_modules=list(tickets),
            errors=[],
        )

    except BackendRestartUnavailable as e:
        logger.error("Chat workflow reload unavailable: %s", e)
        raise HTTPException(status_code=503, detail=safe_http_detail(e, "Backend restart is unavailable"))
    except Exception as e:
        logger.error("Chat workflow reload failed: %s", e)
        raise HTTPException(status_code=500, detail="Failed to reload chat workflow")


@router.post("/module", response_model=ReloadResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="reload_module",
    error_code_prefix="HOT_RELOAD",
)
async def reload_module(request: ReloadRequest):
    """
    Pick up a changed module: schedules a backend restart (#22946); the module is not re-imported in place
    """
    try:
        if not request.module_name:
            raise HTTPException(status_code=400, detail="module_name is required")

        # Import hot reload manager
        from utils.hot_reload_manager import hot_reload_manager

        logger.info("Hot reload request: %s", request.module_name)

        # Check if module is registered
        if not hot_reload_manager.is_watching(request.module_name):
            # Try to register it first
            hot_reload_manager.register_module(request.module_name)

        ticket = await hot_reload_manager.reload_module(request.module_name)

        if ticket is not None:
            return ReloadResponse(
                success=True,
                message=f"Backend {ticket.describe()} for {request.module_name}",
                reloaded_modules=[request.module_name],
            )
        return ReloadResponse(
            success=False,
            message=f"{request.module_name} is not registered for hot reload",
            errors=[request.module_name],
        )

    except BackendRestartUnavailable as e:
        logger.error("Module reload unavailable: %s", e)
        raise HTTPException(status_code=503, detail=safe_http_detail(e, "Backend restart is unavailable"))
    except Exception as e:
        logger.error("Module reload failed: %s", e)
        raise HTTPException(status_code=500, detail="Failed to reload module")


@router.get("/status", response_model=Metadata)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_reload_status",
    error_code_prefix="HOT_RELOAD",
)
async def get_reload_status():
    """
    Get hot reload manager status
    """
    try:
        from utils.hot_reload_manager import hot_reload_manager

        status = await hot_reload_manager.get_status()
        return status

    except Exception as e:
        logger.error("Failed to get reload status: %s", e)
        raise HTTPException(status_code=500, detail="Failed to get status")


@router.post("/start", response_model=DataResponse[HotReloadStatusData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="start_hot_reload",
    error_code_prefix="HOT_RELOAD",
)
async def start_hot_reload():
    """
    Start the hot reload manager
    """
    try:
        from utils.hot_reload_manager import HotReloadDisabled, HotReloadOwnedElsewhere, hot_reload_manager

        await hot_reload_manager.start()

        # Register chat workflow modules
        hot_reload_manager.register_chat_workflow_modules()

        return {
            "success": True,
            "message": ("Hot reload manager started and chat workflow modules registered"),
        }

    except HotReloadOwnedElsewhere as e:
        raise HTTPException(status_code=409, detail=safe_http_detail(e, "Another worker owns the hot reload watcher"))
    except HotReloadDisabled as e:
        raise HTTPException(
            status_code=403, detail=safe_http_detail(e, "Hot reload is development-only and not enabled")
        )
    except Exception as e:
        logger.error("Failed to start hot reload: %s", e)
        raise HTTPException(status_code=500, detail="Failed to start hot reload")


@router.post("/stop", response_model=DataResponse[HotReloadStatusData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="stop_hot_reload",
    error_code_prefix="HOT_RELOAD",
)
async def stop_hot_reload():
    """
    Stop the hot reload manager
    """
    try:
        from utils.hot_reload_manager import hot_reload_manager

        await hot_reload_manager.stop()

        return {"success": True, "message": "Hot reload manager stopped"}

    except Exception as e:
        logger.error("Failed to stop hot reload: %s", e)
        raise HTTPException(status_code=500, detail="Failed to stop hot reload")


@register_health_probe("hot_reload")
async def probe_hot_reload(
    request: Request | None = None,
) -> ComponentHealth:
    """Issue #3333 / #12459: probe registration for the hot-reload file watcher.

    The watcher is dev-only tooling — it starts at boot only when both
    ``AUTOBOT_HOT_RELOAD`` and ``AUTOBOT_DEBUG_MODE`` are on (#22946), or via the
    admin-only ``POST /hot-reload/start`` endpoint, so "not running" is the
    expected steady state in every deployment, including production. Report ``not_applicable`` rather than
    ``degraded`` so this opt-in dev feature never drags overall
    system-health down.
    """
    try:
        from utils.hot_reload_manager import hot_reload_manager

        status = await hot_reload_manager.get_status()
        if status.get("running"):
            return ComponentHealth(name="hot_reload", status="ok")
        return ComponentHealth(
            name="hot_reload",
            status="not_applicable",
            detail="watcher not running (dev-only, off by default — start via POST /hot-reload/start)",
        )
    except Exception as exc:
        return ComponentHealth(
            name="hot_reload",
            status="down",
            detail=f"probe error: {type(exc).__name__}",
        )
