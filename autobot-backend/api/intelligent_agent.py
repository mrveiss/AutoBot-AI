# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Intelligent Agent API Endpoints

Provides REST and WebSocket endpoints for the intelligent agent system.
"""

import asyncio
import time
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket

from api.system_health import ComponentHealth, KnownProbes, register_health_probe
from api.ws_security import enforce_ws_origin
from auth_middleware import authenticate_websocket, check_admin_permission, get_current_user
from autobot_shared.auth.permissions import role_value
from autobot_shared.logging_manager import get_logger
from autobot_shared.websocket_subprotocol import accept_websocket
from chat_command_gate import commands_refused, masked_model_input, refuse_command

if TYPE_CHECKING:
    from intelligence.intelligent_agent import IntelligentAgent

from api.schemas_agent import (
    AgentGoalResponse,
    AgentReloadResponse,
    AgentSystemCapabilitiesResponse,
    GoalRequest,
)
from autobot_shared.client_disconnect import PEER_CLOSED_ERRORS, log_client_disconnect
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from monitoring.prometheus_metrics import get_metrics_manager

# CRITICAL FIX: Use lazy loading to prevent startup deadlock
logger = get_logger(__name__)

# Prometheus metrics instance
prometheus_metrics = get_metrics_manager()

# Global agent instance with module-level lock to prevent race condition on lock initialization
_agent_instance = None
_agent_initialization_lock = asyncio.Lock()  # Issue #395: Initialize at module level to prevent race


def get_lazy_dependencies():
    """Lazy import of heavy dependencies to prevent startup blocking"""
    try:
        from intelligence.intelligent_agent import IntelligentAgent
        from knowledge_factory import get_knowledge_base_async
        from services.llm_service import get_llm_service
        from utils.command_validator import CommandValidator
        from worker_node import WorkerNode

        return (
            IntelligentAgent,
            get_knowledge_base_async,
            get_llm_service,
            CommandValidator,
            WorkerNode,
        )
    except ImportError as e:
        logger.error("Failed to import intelligent agent dependencies: %s", e)
        raise HTTPException(status_code=503, detail="Intelligent agent dependencies not available")


async def get_agent() -> "IntelligentAgent":
    """Get or create the global intelligent agent instance with lazy loading.

    Issue #395: Lock is now initialized at module level to prevent race condition.
    """
    global _agent_instance

    if _agent_instance is not None:
        return _agent_instance

    # Use module-level lock for thread-safe initialization
    async with _agent_initialization_lock:
        if _agent_instance is not None:
            return _agent_instance

        try:
            logger.info("Lazy loading intelligent agent dependencies...")
            (
                IntelligentAgent,
                get_knowledge_base_async,
                get_llm_service,
                CommandValidator,
                WorkerNode,
            ) = get_lazy_dependencies()

            logger.info("Initializing intelligent agent with lazy-loaded dependencies..."),
            kb = await get_knowledge_base_async()
            if kb is None:
                raise RuntimeError("Knowledge base unavailable (init failed or cooling down)")
            _agent_instance = IntelligentAgent(get_llm_service(), kb, WorkerNode(), CommandValidator())
            await _agent_instance.initialize()
            logger.info("✅ Intelligent agent initialized successfully with lazy loading")
            return _agent_instance

        except Exception as e:
            logger.error("Failed to initialize intelligent agent: %s", e)
            raise HTTPException(
                status_code=503,
                detail="Intelligent agent initialization failed",
            )


def _goal_denied(app, user: dict, goal: str):
    """The answer of ``POST /agent/goal``'s permission check: a 403 response, or None when *user* may submit."""
    from api.agent import _check_goal_permission  # the one check of a submitted goal

    return _check_goal_permission(app.state.security_layer, role_value(user.get("role")), goal)


def _socket_refusal(websocket: WebSocket, user: dict, goal: str) -> str | None:
    """Why the socket does not hand *goal* to the agent: a command, or no permission to submit goals."""
    if refused := commands_refused(goal):  # #24482
        return refused
    return "Permission denied to submit goal" if _goal_denied(websocket.app, user, goal) else None


# Router - no prefix needed as it's added when mounting
router = APIRouter(tags=["intelligent-agent"])


@router.post("/process", response_model=AgentGoalResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="process_natural_language_goal",
    error_code_prefix="INTELLIGENT_AGENT",
)
async def process_natural_language_goal(
    request: GoalRequest,
    http_request: Request,
    current_user: dict = Depends(get_current_user),
):
    """
    Process a natural language goal and return the complete result.

    This endpoint processes the goal completely and returns the final result.
    For real-time streaming, use the WebSocket endpoint instead.

    Issue #744: Requires authenticated user.
    """
    # Task type and agent type for Prometheus metrics
    task_type = "natural_language_goal"
    agent_type = "intelligent_agent"

    refuse_command(request.goal)  # #24482
    if denied := _goal_denied(http_request.app, current_user, request.goal):
        return denied
    request.context = masked_model_input(request.context)
    agent = await get_agent()

    start_time = time.time()

    # Collect all chunks into a complete result
    result_chunks = []
    metadata = {}

    async for chunk in agent.process_natural_language_goal(request.goal, context=request.context):
        result_chunks.append(f"[{chunk.chunk_type}] {chunk.content}")

        # Collect metadata from chunks
        if hasattr(chunk, "metadata") and chunk.metadata:
            metadata.update(chunk.metadata)

    execution_time = time.time() - start_time
    result = "\n".join(result_chunks)

    # Record Prometheus task execution metric (success)
    prometheus_metrics.record_task_execution(
        task_type=task_type,
        agent_type=agent_type,
        status="success",
        duration=execution_time,
    )

    return AgentGoalResponse(
        success=True,
        result=result,
        execution_time=execution_time,
        metadata=metadata,
    )


@router.get("/system-info", response_model=AgentSystemCapabilitiesResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_system_info",
    error_code_prefix="INTELLIGENT_AGENT",
)
async def get_system_info(
    current_user: dict = Depends(get_current_user),
):
    """
    Get comprehensive system information and capabilities.

    Issue #744: Requires authenticated user.
    """
    agent = await get_agent()
    system_info = await agent.get_system_status()

    # Handle both initialized and uninitialized states
    if system_info.get("status") == "not_initialized":
        return AgentSystemCapabilitiesResponse(
            os_type="unknown",
            distro="",
            user="",
            capabilities=[],
            available_tools=[],
        )

    # Extract from nested os_info
    os_info = system_info.get("os_info", {})
    capabilities_info = system_info.get("capabilities", {})

    return AgentSystemCapabilitiesResponse(
        os_type=os_info.get("os_type", "unknown"),
        distro=os_info.get("distro", ""),
        user=os_info.get("user", ""),
        capabilities=list(capabilities_info.get("available_tools", {}).keys()),
        available_tools=list(capabilities_info.get("installed_tools", [])),
    )


@register_health_probe(KnownProbes.INTELLIGENT_AGENT)
async def probe_intelligent_agent(
    request: Request | None = None,
) -> ComponentHealth:
    """Issue #3333 / #12459: probe registration for intelligent_agent module.

    Lightweight check: inspect the module-level lazy singleton without forcing
    initialization. ``ok`` if already initialized; ``idle`` if not yet
    initialized — a legitimate cold-start/not-yet-used state, not a failure.
    """
    try:
        if _agent_instance is None:
            return ComponentHealth(
                name="intelligent_agent",
                status="idle",
                detail="agent not yet initialized (lazy singleton, not yet used)",
            )
        return ComponentHealth(name="intelligent_agent", status="ok")
    except Exception as exc:
        return ComponentHealth(
            name="intelligent_agent",
            status="down",
            detail=f"probe error: {type(exc).__name__}",
        )


@router.post("/reload", response_model=AgentReloadResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="reload_agent",
    error_code_prefix="INTELLIGENT_AGENT",
)
async def reload_agent(
    admin_check: bool = Depends(check_admin_permission),
):
    """
    Reload the intelligent agent (development endpoint, thread-safe).

    Issue #744: Requires admin authentication.
    """
    global _agent_instance
    # Issue #481: Use lock when modifying global state to prevent race conditions
    async with _agent_initialization_lock:
        _agent_instance = None
    await get_agent()

    return {"status": "reloaded", "message": "Agent reloaded successfully"}


@router.websocket("/stream")
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="websocket_stream",
    error_code_prefix="INTELLIGENT_AGENT",
)
async def websocket_stream(websocket: WebSocket):
    """
    WebSocket endpoint for real-time streaming interaction with the agent.

    Clients can send natural language goals and receive real-time updates
    as the agent processes and executes commands.

    Issue #17000: this was a direct unauthenticated bypass of the authenticated
    ``POST /process`` twin above -- ``enforce_ws_origin`` was the only check,
    and it passes a non-browser client that simply omits ``Origin``. Authenticate
    before accepting, matching ``api/voice_stream.py``'s ``voice_stream_ws`` and
    ``api/websockets.py`` (#2818): accept-then-close on rejection so the client
    gets a real WS close frame (code + reason) rather than a raw handshake
    rejection indistinguishable from a missing route (#12366, #15745).
    """
    if not await enforce_ws_origin(websocket):
        return
    user = await authenticate_websocket(websocket)
    if user is None:
        await accept_websocket(websocket)
        await websocket.close(code=4001, reason="Authentication required")
        return
    await accept_websocket(websocket)
    logger.info("WebSocket connection established (user=%s)", user.get("username"))
    try:
        agent = await get_agent()

        while True:
            # Receive goal from client
            data = await websocket.receive_json()
            goal = data.get("goal", "")
            context = masked_model_input(data.get("context", {}))

            if not goal:
                await websocket.send_json({"type": "error", "content": "No goal provided"})
                continue
            if refused := _socket_refusal(websocket, user, goal):
                await websocket.send_json({"type": "error", "content": refused})
                continue
            logger.info("Processing WebSocket goal")
            try:
                # Stream chunks back to client
                async for chunk in agent.process_natural_language_goal(goal, context=context):
                    await websocket.send_json(
                        {
                            "type": chunk.chunk_type,
                            "content": chunk.content,
                            "metadata": getattr(chunk, "metadata", {}),
                        }
                    )
                # Send completion signal
                await websocket.send_json({"type": "complete", "content": "Goal processing completed"})
            except Exception as e:
                logger.error("Error processing WebSocket goal: %s", e)
                await websocket.send_json({"type": "error", "content": "Error processing goal"})
    except PEER_CLOSED_ERRORS as disconnect:
        log_client_disconnect(logger, disconnect, "websocket_stream")
    except Exception as e:
        logger.error("WebSocket error: %s", e)
        try:
            await websocket.send_json({"type": "error", "content": "WebSocket error"})
        except Exception as conn_error:
            logger.debug("Connection error: %s", conn_error)  # Connection closed
