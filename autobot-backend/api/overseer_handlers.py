# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Overseer WebSocket Handlers

Provides WebSocket endpoints for:
- Task decomposition and planning
- Step-by-step execution with streaming output
- Real-time progress updates to frontend
- Saving explanations to chat history
"""

import asyncio
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket

from agents.overseer import OverseerAgent, OverseerUpdate, StepExecutorAgent, StepRunResult
from agents.overseer.types import (
    CommandBreakdownPart,
    CommandExplanation,
    OutputExplanation,
    OverseerStepStatus,
)
from api.schemas_agent import OverseerQueryData
from api.schemas_system import OverseerStatusResponse
from api.ws_security import in_active_company, open_authenticated_ws, owns_chat_session
from auth_middleware import get_current_user
from autobot_shared.client_disconnect import PEER_CLOSED_ERRORS
from autobot_shared.env_utils import env_float
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from chat_command_gate import commands_refused
from chat_history import ChatHistoryManager
from security.session_ownership import build_owner_metadata
from services.agent_terminal.session_workspace import release_workspace_hold
from utils.workspaces_root import workspace_owner

logger = get_logger(__name__)

#: How long a disconnect waits for a cancelled query to stop its command before releasing the workspace hold anyway.
DISCONNECT_CANCEL_WAIT_S = env_float("AUTOBOT_OVERSEER_DISCONNECT_CANCEL_WAIT_S", 10.0)


def _dict_to_step_result(step_data: Dict[str, Any]) -> StepRunResult:
    """
    Convert a dictionary to a StepRunResult object.

    Issue #665: Extracted from handle_query to reduce function length and
    improve code reusability.

    Args:
        step_data: Dictionary containing step result data

    Returns:
        StepRunResult object populated from the dict
    """
    cmd_exp = None
    if step_data.get("command_explanation"):
        ce = step_data["command_explanation"]
        cmd_exp = CommandExplanation(
            summary=ce.get("summary", ""),
            breakdown=[
                CommandBreakdownPart(
                    part=p.get("part", ""),
                    explanation=p.get("explanation", ""),
                )
                for p in ce.get("breakdown", [])
            ],
        )

    out_exp = None
    if step_data.get("output_explanation"):
        oe = step_data["output_explanation"]
        out_exp = OutputExplanation(
            summary=oe.get("summary", ""),
            key_findings=oe.get("key_findings", []),
        )

    # Handle status with defensive error handling
    try:
        status = OverseerStepStatus(step_data.get("status", "completed"))
    except ValueError:
        logger.warning("Invalid status '%s', defaulting to COMPLETED", step_data.get("status"))
        status = OverseerStepStatus.COMPLETED

    return StepRunResult(
        task_id=step_data.get("task_id", ""),
        step_number=step_data.get("step_number", 0),
        total_steps=step_data.get("total_steps", 0),
        status=status,
        command=step_data.get("command"),
        command_explanation=cmd_exp,
        output=step_data.get("output"),
        output_explanation=out_exp,
        return_code=step_data.get("return_code"),
        execution_time=step_data.get("execution_time", 0.0),
        error=step_data.get("error"),
        is_streaming=step_data.get("is_streaming", False),
        stream_complete=step_data.get("stream_complete", False),
    )


# Shared chat history manager
_chat_history_manager: ChatHistoryManager | None = None


def _get_chat_history_manager() -> ChatHistoryManager:
    """Get or create chat history manager."""
    global _chat_history_manager
    if _chat_history_manager is None:
        _chat_history_manager = ChatHistoryManager()
    return _chat_history_manager


router = APIRouter(tags=["overseer"])

# Active sessions (session_id -> OverseerAgent)
_active_overseers: Dict[str, OverseerAgent] = {}


class OverseerWebSocketHandler:
    """Handles WebSocket communication for Overseer Agent."""

    def __init__(self, websocket: WebSocket, session_id: str, username: str | None = None):
        """Initialize handler with websocket and session."""
        self.websocket = websocket
        self.session_id = session_id
        self.username = username  # the authenticated user (#23105)
        self.overseer: OverseerAgent | None = None
        self.executor: StepExecutorAgent | None = None
        self.chat_history = _get_chat_history_manager()
        self._current_task: asyncio.Task | None = None

    async def connect(self) -> bool:
        """Set up the session's overseer on a socket its endpoint has authenticated and accepted (#17009)."""
        try:
            # Get or create overseer for this session
            if self.session_id in _active_overseers:
                self.overseer = _active_overseers[self.session_id]
            else:
                self.overseer = OverseerAgent(self.session_id)
                _active_overseers[self.session_id] = self.overseer

            # Create executor for this session
            # Pass session_id as both chat session and PTY session (they should match)
            self.executor = StepExecutorAgent(
                session_id=self.session_id,
                pty_session_id=self.session_id,  # PTY session uses same ID
                chat_history_manager=self.chat_history,
                caller=self.username,
            )

            logger.info("[OverseerWS] Connected: session=%s", self.session_id)
            return True

        except Exception as e:
            logger.error("[OverseerWS] Connection failed: %s", e)
            return False

    async def disconnect(self):
        """Clean up on disconnect, cancelling any running query task."""
        logger.info("[OverseerWS] Disconnected: session=%s", self.session_id)
        try:
            await self._stop_current_task()
        finally:  # a cancelled disconnect still lets go of the hold
            # Keep overseer alive for reconnection
            await self._release_workspace()

    async def _stop_current_task(self) -> None:
        """Cancel the running query and wait, bounded, for its cleanup (Ctrl+C / process kill) to finish."""
        task = self._current_task
        if task and not task.done():
            task.cancel()
            _, pending = await asyncio.wait({task}, timeout=DISCONNECT_CANCEL_WAIT_S)
            if pending:
                logger.warning("[OverseerWS] Query of session %s did not stop in time", self.session_id)
            elif not task.cancelled() and (error := task.exception()) is not None:
                logger.warning("[OverseerWS] Query of session %s failed while stopping: %s", self.session_id, error)

    async def _release_workspace(self) -> None:
        """This socket is done with the chat's workspace; a failure is logged and never fails the disconnect."""
        try:
            if self.executor is not None:
                await release_workspace_hold(workspace_owner(self.session_id), self.executor.workspace_holder)
        except Exception:
            logger.exception("[OverseerWS] Could not release the workspace of session %s", self.session_id)

    async def send_update(self, update: OverseerUpdate):
        """Send an update to the frontend."""
        try:
            await self.websocket.send_json(update.to_dict())
        except Exception as e:
            logger.error("[OverseerWS] Failed to send update: %s", e)

    async def send_json(self, data: Dict[str, Any]):
        """Send raw JSON to frontend."""
        try:
            await self.websocket.send_json(data)
        except Exception as e:
            logger.error("[OverseerWS] Failed to send JSON: %s", e)

    async def save_plan_to_chat(self, plan) -> None:
        """Save execution plan to chat history."""
        try:
            # Format plan as a message
            steps_text = "\n".join(
                [
                    f"  {s.step_number}. {s.description}" + (f"\n     $ {s.command}" if s.command else "")
                    for s in plan.steps
                ]
            )

            message_text = f"""📋 **Execution Plan**

{plan.analysis}

**Steps:**
{steps_text}
"""
            # Build plan object for frontend component rendering
            plan_data = {
                "plan_id": plan.plan_id,
                "analysis": plan.analysis,
                "steps": [
                    {
                        "step_number": s.step_number,
                        "description": s.description,
                        "command": s.command,
                    }
                    for s in plan.steps
                ],
            }

            await self.chat_history.add_message(
                sender="assistant",
                text=message_text,
                message_type="overseer_plan",
                session_id=self.session_id,
                raw_data={
                    "plan": plan_data,  # Full plan object for OverseerPlanMessage component
                    "plan_id": plan.plan_id,
                    "total_steps": len(plan.steps),
                },
            )
            logger.info("[OverseerWS] Saved plan to chat: %s", plan.plan_id)
        except Exception as e:
            logger.error("[OverseerWS] Failed to save plan to chat: %s", e)

    def _format_step_message_text(self, result: StepRunResult) -> str:
        """
        Build human-readable chat message text for a step result.

        Helper for save_step_result_to_chat (Issue #935).
        """
        cmd_explanation = ""
        if result.command_explanation:
            breakdown_text = "\n".join(
                f"  • `{p['part']}`: {p['explanation']}"
                for p in (result.to_dict().get("command_explanation", {}).get("breakdown", []))
            )
            cmd_explanation = (
                f"\n📖 **What this command does:**\n" f"{result.command_explanation.summary}\n\n{breakdown_text}\n"
            )

        output_explanation = ""
        if result.output_explanation:
            findings_text = "\n".join(f"  • {f}" for f in result.output_explanation.key_findings)
            output_explanation = (
                f"\n📊 **What we found:**\n" f"{result.output_explanation.summary}\n\n{findings_text}\n"
            )

        return (
            f"📌 **Step {result.step_number}/{result.total_steps}**\n\n"
            f"**Command:** `{result.command or 'N/A'}`\n"
            f"{cmd_explanation}{output_explanation}"
        )

    async def save_step_result_to_chat(self, result: StepRunResult) -> None:
        """Save step result with explanations to chat history."""
        try:
            message_text = self._format_step_message_text(result)
            step_data = result.to_dict()
            step_data["description"] = f"Step {result.step_number}: {result.command or 'N/A'}"

            await self.chat_history.add_message(
                sender="assistant",
                text=message_text,
                message_type="overseer_step",
                session_id=self.session_id,
                raw_data={
                    "step": step_data,
                    "step_number": result.step_number,
                    "total_steps": result.total_steps,
                    "status": result.status.value,
                    "command": result.command,
                    "return_code": result.return_code,
                },
            )
            logger.info(
                "[OverseerWS] Saved step %d result to chat",
                result.step_number,
            )
        except Exception as e:
            logger.error("[OverseerWS] Failed to save step to chat: %s", e)

    async def _broadcast_plan(self, plan) -> None:
        """
        Save plan to chat history and broadcast it to the frontend.

        Helper for handle_query (Issue #935).
        """
        await self.save_plan_to_chat(plan)
        await self.send_update(
            OverseerUpdate(
                update_type="plan",
                plan_id=plan.plan_id,
                total_steps=len(plan.steps),
                content={
                    "analysis": plan.analysis,
                    "steps": [
                        {
                            "step_number": s.step_number,
                            "description": s.description,
                            "command": s.command,
                        }
                        for s in plan.steps
                    ],
                },
            )
        )

    async def _execute_plan(self, plan) -> None:
        """
        Stream plan execution updates and persist step results to chat.

        Helper for handle_query (Issue #665, #935).
        """
        async for update in self.overseer.orchestrate_execution(plan, self.executor):
            await self.send_update(update)
            if update.update_type == "step_complete" and update.content:
                if isinstance(update.content, dict):
                    await self.save_step_result_to_chat(_dict_to_step_result(update.content))
                elif isinstance(update.content, StepRunResult):
                    await self.save_step_result_to_chat(update.content)

    async def handle_query(self, query: str, context: Dict | None = None):
        """
        Handle a user query through the overseer.

        Runs as a background asyncio Task so the WS loop can receive
        cancel messages while execution is in progress (Issue #935).

        Args:
            query: The user's question or request
            context: Optional conversation context
        """
        logger.info("[OverseerWS] Processing query: %s", query[:100])
        try:
            await self.send_json(
                {
                    "type": "status",
                    "status": "planning",
                    "message": "Analyzing your request...",
                }
            )
            plan = await self.overseer.analyze_query(query, context)
            await self._broadcast_plan(plan)
            await self._execute_plan(plan)
            await self.send_json(
                {
                    "type": "status",
                    "status": "complete",
                    "message": "All steps completed.",
                    "plan_id": plan.plan_id,
                }
            )

        except asyncio.CancelledError:
            logger.info("[OverseerWS] Query cancelled: session=%s", self.session_id)
            await self.send_json(
                {
                    "type": "status",
                    "status": "cancelled",
                    "message": "Execution cancelled.",
                }
            )
            raise

        except Exception as e:
            logger.error("[OverseerWS] Query processing failed: %s", e)
            await self.send_json(
                {
                    "type": "error",
                    "error": "Internal server error",
                    "message": "Failed to process query.",
                }
            )

    async def handle_message(self, data: Dict[str, Any]):
        """
        Handle incoming WebSocket message.

        Message types:
        - query: Process a new user query
        - cancel: Cancel current execution
        - status: Get current status
        """
        msg_type = data.get("type", "query")

        if msg_type == "query":
            query = data.get("query", "")
            context = data.get("context")
            if refused := commands_refused(query):  # #24482: no planner, no log line
                await self.send_json({"type": "error", "error": refused, "message": refused})
            elif query:
                if self._current_task and not self._current_task.done():
                    await self.send_json(
                        {
                            "type": "error",
                            "error": "A query is already running. Send 'cancel' first.",
                        }
                    )
                else:
                    self._current_task = asyncio.create_task(self.handle_query(query, context))
            else:
                await self.send_json(
                    {
                        "type": "error",
                        "error": "No query provided",
                    }
                )

        elif msg_type == "cancel":
            if self._current_task and not self._current_task.done():
                self._current_task.cancel()
                # Cancelled status is sent by handle_query's CancelledError handler
            else:
                await self.send_json(
                    {
                        "type": "status",
                        "status": "cancelled",
                        "message": "No active execution to cancel.",
                    }
                )

        elif msg_type == "status":
            summary = self.overseer.get_plan_summary() if self.overseer else None
            await self.send_json(
                {
                    "type": "status",
                    "status": "active" if self.overseer else "idle",
                    "summary": summary,
                }
            )

        else:
            await self.send_json(
                {
                    "type": "error",
                    "error": f"Unknown message type: {msg_type}",
                }
            )


async def _require_session_owner(request: Request, session_id: str, user: dict) -> None:
    """403 unless *user* owns chat session *session_id* or is an admin (#17009)."""
    if not await owns_chat_session(request, session_id, user):
        raise HTTPException(status_code=403, detail="Not authorized for this session")


@router.websocket("/ws/{session_id}")
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="overseer_websocket",
    error_code_prefix="OVERSEER_HANDLERS",
)
async def overseer_websocket(websocket: WebSocket, session_id: str):
    """
    WebSocket endpoint for Overseer Agent.

    Provides real-time task decomposition and execution with:
    - Streaming command output for long-running commands
    - Automatic command explanations (Part 1: what it does)
    - Automatic output explanations (Part 2: what we're looking at)
    """
    # #17009: this socket plans and runs commands in the session's PTY, so the caller
    # must be authenticated AND own the chat session it names (or be an admin).
    user = await open_authenticated_ws(websocket, allow=lambda user: owns_chat_session(websocket, session_id, user))
    if not user:
        return
    handler = OverseerWebSocketHandler(websocket, session_id, build_owner_metadata(user).get("owner"))

    if not await handler.connect():
        return

    try:
        while True:
            # Receive message
            data = await websocket.receive_json()
            # #21997: the chat may have been assigned to another company since connect; the socket's own active
            # company is already resolved on the connection, so this reads only the stored one.
            if not await in_active_company(websocket, session_id, {}):
                await handler.disconnect()
                await websocket.close(code=1008, reason="Forbidden")
                return
            await handler.handle_message(data)

    except PEER_CLOSED_ERRORS:
        await handler.disconnect()
    except Exception as e:
        logger.error("[OverseerWS] Error: %s", e)
        await handler.disconnect()


@router.post("/query/{session_id}", response_model=OverseerQueryData)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="submit_query",
    error_code_prefix="OVERSEER_HANDLERS",
)
async def submit_query(
    session_id: str,
    query: str,
    request: Request,
    context: Dict | None = None,
    current_user: dict = Depends(get_current_user),
):
    """
    HTTP endpoint for submitting queries (non-WebSocket alternative).

    Returns immediately with plan_id. Use WebSocket for real-time updates.

    Issue #744: Requires authenticated user. #17009: and ownership of the session.
    """
    await _require_session_owner(request, session_id, current_user)
    if refused := commands_refused(query):  # #24482
        return {"success": False, "error": refused}
    try:
        # Get or create overseer
        if session_id in _active_overseers:
            overseer = _active_overseers[session_id]
        else:
            overseer = OverseerAgent(session_id)
            _active_overseers[session_id] = overseer

        # Create plan
        plan = await overseer.analyze_query(query, context)

        return {
            "success": True,
            "plan_id": plan.plan_id,
            "analysis": plan.analysis,
            "steps": [
                {
                    "step_number": s.step_number,
                    "description": s.description,
                    "command": s.command,
                }
                for s in plan.steps
            ],
            "message": "Plan created. Connect via WebSocket for execution.",
        }

    except Exception as e:
        logger.error("[OverseerAPI] Query failed: %s", e)
        return {"success": False, "error": "Internal server error"}


@router.get("/status/{session_id}", response_model=OverseerStatusResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_status",
    error_code_prefix="OVERSEER_HANDLERS",
)
async def get_status(
    session_id: str,
    request: Request,
    current_user: dict = Depends(get_current_user),
):
    """
    Get current overseer status for a session.

    Issue #744: Requires authenticated user. #17009: and ownership of the session.
    """
    await _require_session_owner(request, session_id, current_user)
    if session_id in _active_overseers:
        overseer = _active_overseers[session_id]
        return {
            "active": True,
            "summary": overseer.get_plan_summary(),
        }
    return {"active": False, "summary": None}
