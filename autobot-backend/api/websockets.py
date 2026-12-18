# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
WebSocket API Router for AutoBot

This module handles WebSocket connections for real-time event streaming
between the backend and frontend clients.
"""

import asyncio
import json
import uuid
from typing import Callable, Dict, Optional, Tuple

from fastapi import APIRouter, WebSocket
from starlette.websockets import WebSocketState

from api.ws_security import enforce_ws_origin
from auth_middleware import authenticate_websocket
from autobot_shared.client_disconnect import PEER_CLOSED_ERRORS, log_client_disconnect
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from chat_history.message_schema import ATTACHMENT_NOTICE_TYPE
from events.bus import get_event_bus
from security.session_company import connection_company, session_in_company
from type_defs.common import BROADCAST_EVENT_TYPES, SKIP_WEBSOCKET_PERSISTENCE_TYPES

logger = get_logger(__name__)
router = APIRouter()


# Issue #336: Message type to text/sender mapping functions (extracted from elif chain)
def _format_goal_received(raw_data: dict) -> Tuple[str, str]:
    """Format goal_received event."""
    return f"Goal received: \"{raw_data.get('goal', 'N/A')}\"", "system"


def _format_plan_ready(raw_data: dict) -> Tuple[str, str]:
    """Format plan_ready event."""
    plan_text = raw_data.get("llm_response", "No plan text available.")
    return f"Here is the plan:\n{plan_text}", "bot"


def _format_goal_completed(raw_data: dict) -> Tuple[str, str]:
    """Format goal_completed event."""
    results = json.dumps(raw_data.get("results", {}), indent=2)
    return f"Goal completed. Result: {results}", "system"


def _format_command_execution_start(raw_data: dict) -> Tuple[str, str]:
    """Format command_execution_start event."""
    return f"Executing command: {raw_data.get('command', 'N/A')}", "system"


def _format_command_execution_end(raw_data: dict) -> Tuple[str, str]:
    """Format command_execution_end event."""
    status = raw_data.get("status", "N/A")
    output = raw_data.get("output", "")
    error = raw_data.get("error", "")
    return f"Command finished ({status}). Output: {output or error}", "system"


def _format_error(raw_data: dict) -> Tuple[str, str]:
    """Format error event."""
    return f"Error: {raw_data.get('message', 'Unknown error')}", "error"


def _format_progress(raw_data: dict) -> Tuple[str, str]:
    """Format progress event."""
    return f"Progress: {raw_data.get('message', 'N/A')}", "system"


def _format_llm_response(raw_data: dict) -> Tuple[str, str]:
    """Format llm_response event."""
    return raw_data.get("response", "N/A"), "bot"


def _format_user_message(raw_data: dict) -> Tuple[str, str]:
    """Format user_message event."""
    return raw_data.get("message", "N/A"), "user"


def _format_thought(raw_data: dict) -> Tuple[str, str]:
    """Format thought event."""
    return json.dumps(raw_data.get("thought", {}), indent=2), "thought"


def _format_tool_code(raw_data: dict) -> Tuple[str, str]:
    """Format tool_code event."""
    return raw_data.get("code", "N/A"), "tool-code"


def _format_tool_output(raw_data: dict) -> Tuple[str, str]:
    """Format tool_output event."""
    return raw_data.get("output", "N/A"), "tool-output"


def _format_settings_updated(raw_data: dict) -> Tuple[str, str]:
    """Format settings_updated event."""
    return "Settings updated successfully.", "system"


def _format_file_uploaded(raw_data: dict) -> Tuple[str, str]:
    """Format file_uploaded event."""
    return f"File uploaded: {raw_data.get('filename', 'N/A')}", "system"


def _format_knowledge_base_update(raw_data: dict) -> Tuple[str, str]:
    """Format knowledge_base_update event."""
    return f"Knowledge Base updated: {raw_data.get('type', 'N/A')}", "system"


def _format_llm_status(raw_data: dict) -> Tuple[str, str]:
    """Format llm_status event."""
    status = raw_data.get("status", "N/A")
    model = raw_data.get("model", "N/A")
    message = raw_data.get("message", "")
    sender = "error" if status == "disconnected" else "system"
    return f"LLM ({model}) connection {status}. {message}", sender


def _format_diagnostics_report(raw_data: dict) -> Tuple[str, str]:
    """Format diagnostics_report event."""
    return f"Diagnostics Report: {json.dumps(raw_data, indent=2)}", "system"


def _format_user_permission_request(raw_data: dict) -> Tuple[str, str]:
    """Format user_permission_request event."""
    return f"User Permission Request: {json.dumps(raw_data, indent=2)}", "system"


def _format_workflow_step_started(raw_data: dict) -> Tuple[str, str]:
    """Format workflow_step_started event."""
    workflow_id = raw_data.get("workflow_id", "N/A")[:8]
    step_desc = raw_data.get("description", "N/A")
    return f"🔄 Workflow {workflow_id}: Started step - {step_desc}", "workflow"


def _format_workflow_step_completed(raw_data: dict) -> Tuple[str, str]:
    """Format workflow_step_completed event."""
    workflow_id = raw_data.get("workflow_id", "N/A")[:8]
    step_desc = raw_data.get("description", "N/A")
    result = raw_data.get("result", "Completed")
    text = f"✅ Workflow {workflow_id}: Completed step - {step_desc}. Result: {result}"
    return text, "workflow"


def _format_workflow_approval_required(raw_data: dict) -> Tuple[str, str]:
    """Format workflow_approval_required event."""
    workflow_id = raw_data.get("workflow_id", "N/A")[:8]
    step_desc = raw_data.get("description", "N/A")
    return f"⏸️ Workflow {workflow_id}: Approval required for - {step_desc}", "workflow"


def _format_workflow_completed(raw_data: dict) -> Tuple[str, str]:
    """Format workflow_completed event."""
    workflow_id = raw_data.get("workflow_id", "N/A")[:8]
    total_steps = raw_data.get("total_steps", 0)
    text = f"🎉 Workflow {workflow_id}: Completed successfully with {total_steps} steps"
    return text, "workflow"


def _format_workflow_failed(raw_data: dict) -> Tuple[str, str]:
    """Format workflow_failed event."""
    workflow_id = raw_data.get("workflow_id", "N/A")[:8]
    error = raw_data.get("error", "Unknown error")
    return f"❌ Workflow {workflow_id}: Failed - {error}", "workflow-error"


def _format_workflow_cancelled(raw_data: dict) -> Tuple[str, str]:
    """Format workflow_cancelled event."""
    workflow_id = raw_data.get("workflow_id", "N/A")[:8]
    return f"Workflow {workflow_id}: Cancelled by user", "workflow"


# Issue #3232: Chain-of-thought event formatters
def _format_agent_step_start(raw_data: dict) -> Tuple[str, str]:
    """Format agent.step.start event."""
    step_name = raw_data.get("step_name", "unknown")
    agent_type = raw_data.get("agent_type", "")
    label = f"{agent_type}/{step_name}" if agent_type else step_name
    return f"Step started: {label}", "agent-step"


def _format_agent_step_complete(raw_data: dict) -> Tuple[str, str]:
    """Format agent.step.complete event."""
    step_name = raw_data.get("step_name", "unknown")
    duration_ms = raw_data.get("duration_ms", 0)
    summary = raw_data.get("output_summary") or "done"
    return f"Step complete: {step_name} ({duration_ms:.0f}ms) — {summary}", "agent-step"


def _format_agent_tool_call(raw_data: dict) -> Tuple[str, str]:
    """Format agent.tool.call event."""
    tool_name = raw_data.get("tool_name", "unknown")
    return f"Tool call: {tool_name}", "agent-tool"


def _format_agent_tool_result(raw_data: dict) -> Tuple[str, str]:
    """Format agent.tool.result event."""
    tool_name = raw_data.get("tool_name", "unknown")
    duration_ms = raw_data.get("duration_ms", 0)
    success = raw_data.get("success", True)
    status = "ok" if success else "error"
    return f"Tool result: {tool_name} [{status}] ({duration_ms:.0f}ms)", "agent-tool"


def _format_agent_llm_chunk(raw_data: dict) -> Tuple[str, str]:
    """Format agent.llm.chunk event (token streaming)."""
    chunk = raw_data.get("chunk", "")
    return chunk, "agent-llm-chunk"


def _format_agent_plan(raw_data: dict) -> Tuple[str, str]:
    """Format agent.plan event."""
    step_count = raw_data.get("step_count", 0)
    steps = raw_data.get("steps", [])
    summary = "; ".join(steps[:3])
    if step_count > 3:
        summary += f" … (+{step_count - 3} more)"
    return f"Plan ({step_count} steps): {summary}", "agent-plan"


def _format_canvas_cell(raw_data: dict) -> Tuple[str, str]:
    """Format canvas_cell event (pass-through, not logged to chat history)."""
    return None, "canvas"


# Issue #336: Dispatch table for message type formatting
MESSAGE_TYPE_FORMATTERS: Dict[str, Callable[[dict], Tuple[str, str]]] = {
    "goal_received": _format_goal_received,
    "plan_ready": _format_plan_ready,
    "goal_completed": _format_goal_completed,
    "command_execution_start": _format_command_execution_start,
    "command_execution_end": _format_command_execution_end,
    "error": _format_error,
    "progress": _format_progress,
    "llm_response": _format_llm_response,
    "user_message": _format_user_message,
    "thought": _format_thought,
    "tool_code": _format_tool_code,
    "tool_output": _format_tool_output,
    "settings_updated": _format_settings_updated,
    "file_uploaded": _format_file_uploaded,
    "knowledge_base_update": _format_knowledge_base_update,
    "llm_status": _format_llm_status,
    "diagnostics_report": _format_diagnostics_report,
    "user_permission_request": _format_user_permission_request,
    "workflow_step_started": _format_workflow_step_started,
    "workflow_step_completed": _format_workflow_step_completed,
    "workflow_approval_required": _format_workflow_approval_required,
    "workflow_completed": _format_workflow_completed,
    "workflow_failed": _format_workflow_failed,
    "workflow_cancelled": _format_workflow_cancelled,
    # Issue #3232: Chain-of-thought events
    "agent.step.start": _format_agent_step_start,
    "agent.step.complete": _format_agent_step_complete,
    "agent.tool.call": _format_agent_tool_call,
    "agent.tool.result": _format_agent_tool_result,
    "agent.llm.chunk": _format_agent_llm_chunk,
    "agent.plan": _format_agent_plan,
    # MVA-370: Canvas cell streaming events
    "canvas_cell": _format_canvas_cell,
}

# Issue #14342 (review follow-up): these are UI telemetry — step/tool/workflow
# progress the frontend renders live — not something the user or assistant
# said. #14342 fixed *where* they are stored (their own session instead of a
# bucket no session reader touched); before that fix an LLM context builder
# could never see them, so nothing filtered them there. Now that they reach a
# session, `api/chat.py`'s context builders must exclude them by this same
# dispatch table, or the model receives them as conversation turns and they
# evict real dialogue from a message_limit-bounded window. `user_message` and
# `llm_response` are the two keys in this table that ARE a conversation turn
# (the user's own text; the assistant's own reply) and stay eligible.
NON_CONVERSATIONAL_WEBSOCKET_MESSAGE_TYPES: frozenset[str] = frozenset(  # + the stored attachment notice (#21006)
    MESSAGE_TYPE_FORMATTERS
).union({ATTACHMENT_NOTICE_TYPE}) - {"user_message", "llm_response"}


def _format_event_for_chat(message_type: str, raw_data: dict) -> Tuple[str | None, str]:
    """Format event data for chat history (Issue #336 - extracted dispatch helper).

    Args:
        message_type: The event type
        raw_data: The event payload

    Returns:
        Tuple of (formatted_text, sender) or (None, "system") if no formatter
    """
    formatter = MESSAGE_TYPE_FORMATTERS.get(message_type)
    if formatter:
        return formatter(raw_data)
    return None, "system"


async def register_canvas_streaming_task(canvas_id: str, cell_id: str, task: asyncio.Task) -> None:
    """Register a canvas cell streaming task for cancellation support (MVA-370).

    Args:
        canvas_id: The canvas ID
        cell_id: The cell ID
        task: The asyncio.Task for the streaming operation
    """
    async with _canvas_tasks_lock:
        key = (canvas_id, cell_id)
        _canvas_streaming_tasks[key] = task
        logger.debug(f"Registered streaming task for canvas {canvas_id}, cell {cell_id}")


async def unregister_canvas_streaming_task(canvas_id: str, cell_id: str) -> None:
    """Unregister a canvas cell streaming task (MVA-370).

    Args:
        canvas_id: The canvas ID
        cell_id: The cell ID
    """
    async with _canvas_tasks_lock:
        key = (canvas_id, cell_id)
        if key in _canvas_streaming_tasks:
            del _canvas_streaming_tasks[key]
            logger.debug(f"Unregistered streaming task for canvas {canvas_id}, cell {cell_id}")


def get_canvas_cell_event(cell_id: str, seq: int, delta: str, state: str, canvas_id: Optional[str] = None) -> dict:
    """Create a canvas_cell WebSocket event (MVA-370).

    Args:
        cell_id: The cell ID
        seq: The sequence number for this delta
        delta: The content delta/chunk
        state: The current cell state (queued, skeleton, streaming, complete, etc.)
        canvas_id: Optional canvas ID for context

    Returns:
        A formatted WebSocket event dict ready to send
    """
    return {
        "type": "canvas_cell",
        "payload": {
            "cellId": cell_id,
            "canvasId": canvas_id,
            "seq": seq,
            "delta": delta,
            "state": state,
        },
    }


async def _handle_canvas_cancel(data: dict, current_user_id: str) -> None:
    """Handle canvas_cancel message from client (MVA-370).

    Cancels the streaming task for the specified cell. Verifies that the
    requesting user owns the cell before cancelling (MVA-362 security fix).

    Args:
        data: The message data with cellId
        current_user_id: Authenticated user ID from the WebSocket session
    """
    try:
        cell_id = data.get("cellId")
        canvas_id = data.get("canvasId")

        if not cell_id:
            logger.warning("canvas_cancel message missing cellId")
            return

        # Validate cellId format before DB lookup
        try:
            cell_uuid = uuid.UUID(cell_id)
        except ValueError:
            logger.warning("canvas_cancel: invalid cellId format")
            return

        # Verify ownership: only the cell owner may cancel their streaming task
        from sqlalchemy import select

        from canvas.models import CanvasCell
        from user_management.database import db_session_context

        async with db_session_context() as session:
            result = await session.execute(select(CanvasCell).where(CanvasCell.id == cell_uuid))
            cell = result.scalar_one_or_none()

        if cell is None or cell.user_id != current_user_id:
            logger.warning(
                "canvas_cancel: forbidden - cell %s not owned by user %s",
                cell_id,
                current_user_id,
            )
            return

        # Try to find and cancel the streaming task
        async with _canvas_tasks_lock:
            # Search through all tasks for this cell
            keys_to_remove = [
                k for k in _canvas_streaming_tasks.keys() if k[1] == cell_id and (not canvas_id or k[0] == canvas_id)
            ]

            for key in keys_to_remove:
                task = _canvas_streaming_tasks[key]
                if not task.done():
                    task.cancel()
                    logger.info(f"Cancelled streaming task for cell {cell_id}")
                del _canvas_streaming_tasks[key]
    except Exception as e:
        logger.error(f"Error handling canvas_cancel: {e}")


async def _handle_command_approval(websocket: WebSocket, data: dict, user: dict) -> None:
    """Handle command approval message from frontend (Issue #336 - extracted helper).

    Args:
        websocket: The WebSocket connection
        data: The command approval data
        user: The connection's verified user -- the only approver (#17052)
    """
    logger.info("Received command approval via WebSocket: %s", data)

    terminal_session_id = data.get("terminal_session_id")
    if not terminal_session_id:
        logger.warning("Received approval message without terminal_session_id")
        return

    approved = data.get("approved", False)
    try:
        from api.agent_terminal_access import approve_over_websocket

        result = await approve_over_websocket(data, user)

        logger.info("Command approval result: %s", result.get("status"))

        await websocket.send_json(
            {
                "type": "approval_processed",
                "payload": {
                    "terminal_session_id": terminal_session_id,
                    "approved": approved,
                    "result": result,
                },
            }
        )
    except Exception as approval_error:
        logger.error("Error processing approval: %s", approval_error, exc_info=True)
        await websocket.send_json(
            {
                "type": "approval_error",
                "payload": {"error": str(approval_error)},
            }
        )


async def _add_to_chat_history(chat_history_manager, message_type: str, raw_data: dict) -> None:
    """Add message to chat history if conditions are met (Issue #315 - extracted).

    Args:
        chat_history_manager: Chat history manager instance
        message_type: The message type
        raw_data: The message data
    """
    text, sender = _format_event_for_chat(message_type, raw_data)

    # Issue #14342: the event payload is the only session context a broadcast
    # event carries (the /ws connection itself is not session-scoped). Route
    # on it when the producer set it; fall back to the default bucket
    # otherwise, same as before, instead of always mixing every session in.
    session_id = raw_data.get("session_id") if isinstance(raw_data, dict) else None

    # Add to chat history if we have meaningful text and chat_history_manager is available
    # Issue #350 Root Cause Fix: Skip message types that are explicitly persisted elsewhere
    if text and chat_history_manager and message_type not in SKIP_WEBSOCKET_PERSISTENCE_TYPES:
        try:
            await chat_history_manager.add_message(
                sender=sender,
                text=text,
                message_type=message_type,
                raw_data=raw_data,
                session_id=session_id,
            )
        except Exception as e:
            logger.error("Failed to add message to chat history: %s", e)


async def _persist_event_to_chat_history(event_data: dict) -> None:
    """Persist one published event to chat history, independent of delivery.

    Issue #14814: registered once as the event manager's persistence hook, so
    history is written even when no WebSocket client is connected.  Resolves the
    manager lazily — it does not exist yet at import time.
    """
    from utils.resource_factory import ResourceFactory

    manager = ResourceFactory.get_initialized_chat_history_manager()
    if manager is None:
        return
    payload = event_data.get("payload") or {}
    await _add_to_chat_history(manager, event_data.get("type", "default"), payload)


def register_chat_history_persistence() -> None:
    """Wire event persistence into the event manager (Issue #14814).

    Called once during application startup.  Idempotent — re-registering
    replaces the same hook.
    """
    try:
        get_event_bus().register_persistence_hook(_persist_event_to_chat_history)
        logger.info("Chat-history persistence hook registered with event manager")
    except Exception as e:
        logger.error("Failed to register chat-history persistence hook: %s", e)


async def _event_is_for_user(event_data: dict, current_user_id: str, owner_cache: dict, company=None) -> bool:
    """Decide whether one broadcast event may be shown to this connection.

    Issue #14814 made ``/ws`` delivery additive so several clients could receive
    events. That fixed delivery but widened an existing leak: this endpoint has
    no channel scoping, so every connected client would otherwise see every
    ``PersistStrategy.NONE`` event, including other users' sessions.

    Scoping rules, in order:

    * an explicit ``user_id`` in the payload must match this connection;
    * a ``session_id``/``chat_id``/``conversation_id`` resolving to a session this user owns (#17428);
    * anything else is WITHHELD unless its ``type`` is declared in
      ``BROADCAST_EVENT_TYPES`` -- infrastructure telemetry with no tenant.

    Fails **closed** (#17428, owner ruling): an unresolvable owner withholds,
    and a broadcast is a declaration a reviewer sees rather than a default.
    """
    payload = event_data.get("payload") or {}
    if not isinstance(payload, dict):
        return True

    claimed_user = payload.get("user_id")
    if claimed_user is not None:
        return str(claimed_user) == current_user_id

    session_id = next((payload[k] for k in ("session_id", "chat_id", "conversation_id") if payload.get(k)), None)
    if not session_id:
        return event_data.get("type") in BROADCAST_EVENT_TYPES

    session_id = str(session_id)
    if session_id in owner_cache:
        return owner_cache[session_id]

    allowed = False
    try:
        from utils.resource_factory import ResourceFactory

        manager = ResourceFactory.get_initialized_chat_history_manager()
        if manager is not None:
            owner = await manager.get_session_owner(session_id)
            # #17428: unresolved owner withholds unless the type is declared.
            declared = event_data.get("type") in BROADCAST_EVENT_TYPES
            allowed = declared if owner is None else str(owner) == current_user_id
            if allowed and owner is not None and company is not None:  # #21997: another company's chat is withheld
                allowed = await session_in_company(manager, session_id, company)
    except Exception as exc:
        logger.warning("Could not resolve session owner for %s, withholding: %s", session_id, exc)
        allowed = False

    owner_cache[session_id] = allowed
    return allowed


async def _create_broadcast_event_handler(websocket: WebSocket, chat_history_manager, current_user_id="", company=None):
    """Create broadcast event handler function (Issue #315 - extracted).

    *company* is the connection's active company (#21997); events of a chat in another one are withheld.
    """
    # Per-connection memo so a burst on one session costs a single lookup.
    owner_cache: dict[str, bool] = {}

    async def broadcast_event(event_data: dict):
        """Send one event to this WebSocket client.

        #14814: persistence deliberately does NOT happen here.  It used to,
        which meant chat history was only written as a side effect of a client
        being attached — with no client, events were never persisted at all.
        History is now written once at publish time, independently of delivery.
        """
        try:
            # #14814 follow-up: this endpoint has no channel scoping, so filter
            # per event rather than shipping every user's traffic to everyone.
            if not await _event_is_for_user(event_data, current_user_id, owner_cache, company):
                return
            await websocket.send_json(event_data)
        except RuntimeError as e:
            lost = "websocket" in str(e).lower() or "connection" in str(e).lower()
            (logger.info if lost else logger.error)("WebSocket broadcast failed (lost=%s): %s", lost, e)
            raise  # #23255: the ClientSender must see the failure to drop and close this client
        except Exception as e:
            logger.error("Unexpected error in WebSocket broadcast: %s", e)
            raise

    return broadcast_event


async def _websocket_message_receive_loop(websocket: WebSocket, current_user_id: str, user: dict) -> None:
    """Main message receive loop for WebSocket (Issue #315 - extracted).

    Args:
        websocket: The WebSocket connection
        current_user_id: Authenticated user ID for ownership checks
        user: The verified user dict, for decisions that need more than an id (#17052)
    """
    while True:
        # Check connection state before each operation
        if websocket.client_state != WebSocketState.CONNECTED:
            logger.info(f"WebSocket state changed to {websocket.client_state}, ending loop")
            break

        try:
            # ROOT CAUSE FIX: Replace timeout with natural message receive
            message = await websocket.receive_text()
            # No timeout needed - WebSocketDisconnect will be raised on disconnect
        except PEER_CLOSED_ERRORS as e:
            log_client_disconnect(logger, e, "_websocket_message_receive_loop")
            break
        except Exception as e:
            logger.error("Error receiving message: %s", e)
            # Check if it's a connection error vs other error
            if "connection" in str(e).lower() or "closed" in str(e).lower():
                logger.info("Connection-related error detected, ending WebSocket loop")
                break
            else:
                # Other errors, continue trying
                continue

        # Issue #336: Use extracted helper for message handling
        await _handle_websocket_message(websocket, message, current_user_id, user)


async def _handle_websocket_message(websocket: WebSocket, message: str, current_user_id: str, user: dict) -> None:
    """Handle incoming WebSocket message (Issue #336 - extracted helper).

    Args:
        websocket: The WebSocket connection
        message: The raw message string
        current_user_id: Authenticated user ID from the WebSocket session
        user: The verified user dict from the WebSocket session
    """
    try:
        data = json.loads(message)
        msg_type = data.get("type")

        if msg_type == "user_message":
            logger.debug("Received user message via WebSocket: %s", data)
        elif msg_type == "pong":
            logger.debug("Received pong from client")
        elif msg_type == "command_approval":
            await _handle_command_approval(websocket, data, user)
        elif msg_type == "canvas_cancel":
            await _handle_canvas_cancel(data, current_user_id)
    except json.JSONDecodeError:
        logger.warning("Received invalid JSON via WebSocket: %s", message)


# Connected WebSocket clients for NPU workers
_npu_worker_ws_clients: list[WebSocket] = []
_npu_events_subscribed = False

# Lock for thread-safe access to _npu_worker_ws_clients
_ws_clients_lock = asyncio.Lock()

# Lock for thread-safe access to _npu_events_subscribed (Issue #513 - race condition fix)
import threading

from autobot_shared.websocket_subprotocol import accept_websocket

_npu_events_lock = threading.Lock()


# MVA-370: Canvas cell streaming task registry
# Tracks active streaming tasks by (canvas_id, cell_id) -> Task
_canvas_streaming_tasks: Dict[tuple, asyncio.Task] = {}
_canvas_tasks_lock = asyncio.Lock()


@router.websocket("/ws-test")
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="websocket_test_endpoint",
    error_code_prefix="WEBSOCKETS",
)
async def websocket_test_endpoint(websocket: WebSocket):
    """Simple test WebSocket endpoint without event manager integration."""
    if not await enforce_ws_origin(websocket):
        return
    # Issue #2818: Authenticate before accepting connection. Issue #12366: accept-then-close on rejection so the
    # client gets a real close frame (code + reason) instead of an HTTP 403 indistinguishable from a missing route.
    user = await authenticate_websocket(websocket)
    if user is None:
        await accept_websocket(websocket)
        await websocket.close(code=4001, reason="Authentication required")
        return

    try:
        await accept_websocket(websocket)
        logger.info("Test WebSocket connected successfully")
        await websocket.send_json({"type": "connected", "message": "Test connection successful"})

        while websocket.client_state == WebSocketState.CONNECTED:
            try:
                # No timeout - WebSocketDisconnect will be raised on disconnect
                message = await websocket.receive_text()
                await websocket.send_json({"type": "echo", "message": message})
            except PEER_CLOSED_ERRORS as disconnect:
                log_client_disconnect(logger, disconnect, "websocket_test_endpoint")
                break
            except Exception as e:
                logger.error("Error in test WebSocket: %s", e)
                break

    except Exception as e:
        logger.error("Test WebSocket error: %s", e)
    finally:
        logger.info("Test WebSocket disconnected")


def _get_chat_history_manager(websocket: WebSocket):
    """
    Get chat_history_manager from WebSocket app.state.

    Issue #665: Extracted from websocket_endpoint to reduce function length.

    Args:
        websocket: WebSocket connection

    Returns:
        chat_history_manager or None if not available
    """
    try:
        if hasattr(websocket.scope.get("app"), "state"):
            manager = getattr(websocket.scope["app"].state, "chat_history_manager", None)
            if manager:
                logger.info("Successfully accessed chat_history_manager from app.state")
            else:
                logger.warning("chat_history_manager not available in app.state")
            return manager
        logger.warning("app.state not available in WebSocket scope")
        return None
    except Exception as e:
        logger.error("Failed to access chat_history_manager: %s", e)
        return None


def _register_event_manager_broadcast(broadcast_event: Callable, websocket: WebSocket) -> None:
    """
    Register this connection's broadcast callback with the event manager.

    Issue #665: Extracted from websocket_endpoint to reduce function length.
    Issue #14814: additive registration — registering a second client no longer
    displaces the first.
    """
    try:
        get_event_bus().register_ws_broadcast(broadcast_event, websocket.close)
        logger.info("Registered WebSocket broadcast with event manager")
    except Exception as e:
        logger.warning("Failed to register WebSocket broadcast, continuing: %s", e)


def _unregister_event_manager_broadcast(broadcast_event: Callable) -> None:
    """
    Unregister only *this* connection's broadcast callback.

    Issue #665: Extracted from websocket_endpoint to reduce function length.
    Issue #14814: this used to clear the single global callback, so one client
    disconnecting silenced every other client that was still connected.
    """
    try:
        get_event_bus().unregister_ws_broadcast(broadcast_event)
        logger.info("WebSocket broadcast unregistered from event manager")
    except Exception as e:
        logger.error("Error during event manager cleanup: %s", e)


@router.websocket("/ws")
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="websocket_endpoint",
    error_code_prefix="WEBSOCKETS",
)
async def websocket_endpoint(websocket: WebSocket):
    """
    WebSocket endpoint for real-time event stream between backend and frontend.

    DEPRECATED (#14822): ``/api/ws/live`` is the canonical event socket. It
    subscribes per channel and fans out per client, where this endpoint
    broadcasts every event to every connected client with no scoping. The
    AutoBot frontend moved to ``/ws/live``; this route remains for external or
    pinned clients and is no longer the model new work should target.

    Issue #665: Refactored to use extracted helper methods.
    Issue #2818: Authenticate before accepting connection.
    Issue #14814: broadcast registration is per-connection, so several clients
    can be attached at once.
    """
    if not await enforce_ws_origin(websocket):
        return
    # Issue #2818: Authenticate before accepting connection. Issue #12366: accept-then-close on rejection so the
    # client gets a real close frame (code + reason) instead of an HTTP 403 indistinguishable from a missing route.
    user = await authenticate_websocket(websocket)
    if user is None:
        await accept_websocket(websocket)
        await websocket.close(code=4001, reason="Authentication required")
        return
    if (company := await connection_company(websocket, user)) is None:  # #21997: the active company, once
        return

    # Extract stable user ID for ownership checks (mirrors canvas.py _user_id())
    current_user_id: str = user.get("user_id") or user.get("id") or user.get("username", "")

    try:
        await accept_websocket(websocket)
        logger.info("WebSocket connected from client: %s", websocket.client)

        await websocket.send_json(
            {
                "type": "connection_established",
                "payload": {"message": "WebSocket connected successfully"},
            }
        )
    except Exception as e:
        logger.error("Failed to accept WebSocket connection: %s", e, exc_info=True)
        return

    # Issue #665: Use helper for chat history manager access
    chat_history_manager = _get_chat_history_manager(websocket)

    broadcast_event = await _create_broadcast_event_handler(websocket, chat_history_manager, current_user_id, company)

    # Issue #665: Use helper for event manager registration
    _register_event_manager_broadcast(broadcast_event, websocket)

    try:
        await _websocket_message_receive_loop(websocket, current_user_id, user)
    except PEER_CLOSED_ERRORS as disconnect:
        log_client_disconnect(logger, disconnect, "websocket_endpoint")
    except Exception as e:
        logger.error("WebSocket error: %s", e, exc_info=True)
    finally:
        # Issue #665: Use helper for cleanup
        # Issue #14814: unregister this connection only, never the global slot.
        _unregister_event_manager_broadcast(broadcast_event)
        logger.info("WebSocket connection cleanup completed")


@router.websocket("/ws/npu-workers")
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="npu_workers_websocket_endpoint",
    error_code_prefix="WEBSOCKETS",
)
async def npu_workers_websocket_endpoint(websocket: WebSocket):
    """
    WebSocket endpoint for real-time NPU worker status updates.

    Handles:
    - Real-time worker status broadcasting
    - Worker added/updated/removed events
    - Worker metrics updates
    - Initial worker list on connection

    Issue #2818: Authenticate before accepting connection.
    """
    if not await enforce_ws_origin(websocket):
        return
    # Issue #2818: Authenticate before accepting connection. Issue #12366: accept-then-close on rejection so the
    # client gets a real close frame (code + reason) instead of an HTTP 403 indistinguishable from a missing route.
    user = await authenticate_websocket(websocket)
    if user is None:
        await accept_websocket(websocket)
        await websocket.close(code=4001, reason="Authentication required")
        return

    try:
        await accept_websocket(websocket)
        logger.info("NPU Worker WebSocket connected from client: %s", websocket.client)

        # Add to connected clients (thread-safe)
        async with _ws_clients_lock:
            _npu_worker_ws_clients.append(websocket)

        # Send initial worker list (Issue #315 - refactored)
        await _send_initial_worker_list(websocket)

        # Keep connection alive and handle incoming messages (Issue #315 - refactored)
        await _npu_message_receive_loop(websocket)

    except Exception as e:
        logger.error("NPU Worker WebSocket error: %s", e, exc_info=True)
    finally:
        # Remove from connected clients (thread-safe)
        async with _ws_clients_lock:
            if websocket in _npu_worker_ws_clients:
                _npu_worker_ws_clients.remove(websocket)
        logger.info("NPU Worker WebSocket connection cleanup completed")


# Issue #315: NPU worker event type mapping (dispatch table pattern)
_NPU_EVENT_TYPE_MAP = {
    "worker.status.changed": lambda data: {
        "type": "worker_update",
        "worker": data.get("worker", {}),
    },
    "worker.added": lambda data: {
        "type": "worker_added",
        "worker": data.get("worker", {}),
    },
    "worker.updated": lambda data: {
        "type": "worker_update",
        "worker": data.get("worker", {}),
    },
    "worker.removed": lambda data: {
        "type": "worker_removed",
        "worker_id": data.get("worker_id", ""),
    },
    "worker.metrics.updated": lambda data: {
        "type": "worker_metrics_update",
        "worker_id": data.get("worker_id", ""),
        "metrics": data.get("data", {}).get("metrics", {}),
    },
}


def _prepare_npu_worker_message(event_data: dict) -> dict:
    """Prepare WebSocket message from NPU worker event (Issue #315 - refactored).

    Args:
        event_data: Event data containing type and payload

    Returns:
        Formatted message dict, or empty dict if event type unknown
    """
    event_type = event_data.get("event", "")
    formatter = _NPU_EVENT_TYPE_MAP.get(event_type)
    return formatter(event_data) if formatter else {}


async def broadcast_npu_worker_event(event_data: dict):
    """
    Broadcast NPU worker event to all connected WebSocket clients.

    Args:
        event_data: Event data containing type and payload
    """
    if not _npu_worker_ws_clients:
        return

    # Prepare message based on event type (Issue #315 - refactored)
    message = _prepare_npu_worker_message(event_data)
    if not message:
        return

    # Broadcast to all connected clients (thread-safe) (Issue #315 - refactored)
    disconnected_clients = []

    async with _ws_clients_lock:
        clients_copy = list(_npu_worker_ws_clients)

    for client in clients_copy:
        success = await _broadcast_to_client(client, message)
        if not success:
            disconnected_clients.append(client)

    # Remove disconnected clients (thread-safe)
    await _cleanup_disconnected_clients(disconnected_clients)


def _format_worker_for_frontend(w) -> dict:
    """Format worker data for frontend consumption (Issue #372 - uses model method).

    Args:
        w: NPUWorkerDetails object

    Returns:
        Formatted worker dictionary
    """
    # Delegate to model method to reduce feature envy (Issue #372)
    return w.to_event_dict()


async def _send_initial_worker_list(websocket: WebSocket) -> None:
    """Send initial worker list to newly connected client (Issue #315 - extracted).

    Args:
        websocket: The WebSocket connection
    """
    try:
        from services.npu_worker_manager import get_worker_manager

        worker_manager = await get_worker_manager()
        workers = await worker_manager.list_workers()

        # Convert workers to frontend format
        workers_data = [_format_worker_for_frontend(w) for w in workers]

        await websocket.send_json({"type": "initial_workers", "workers": workers_data})

    except Exception as e:
        logger.error("Failed to send initial worker list: %s", e, exc_info=True)


async def _npu_message_receive_loop(websocket: WebSocket) -> None:
    """Main message receive loop for NPU worker WebSocket (Issue #315 - extracted).

    Args:
        websocket: The WebSocket connection
    """
    while websocket.client_state == WebSocketState.CONNECTED:
        try:
            # No timeout - WebSocketDisconnect will be raised on disconnect
            message = await websocket.receive_text()
            await _handle_npu_websocket_message(websocket, message)

        except PEER_CLOSED_ERRORS as disconnect:
            log_client_disconnect(logger, disconnect, "_npu_message_receive_loop")
            break
        except Exception as e:
            logger.error("Error in NPU worker WebSocket: %s", e)
            if "connection" in str(e).lower() or "closed" in str(e).lower():
                logger.info("Connection-related error, ending WebSocket loop")
                break
            else:
                continue


async def _handle_npu_websocket_message(websocket: WebSocket, message: str) -> None:
    """Handle incoming NPU worker WebSocket message (Issue #315 - extracted).

    Args:
        websocket: The WebSocket connection
        message: The raw message string
    """
    try:
        data = json.loads(message)
        if data.get("type") == "ping":
            await websocket.send_json({"type": "pong"})
        else:
            logger.debug("Received NPU worker WebSocket message: %s", data)
    except json.JSONDecodeError:
        logger.warning("Received invalid JSON via NPU worker WebSocket: %s", message)


async def _broadcast_to_client(client: WebSocket, message: dict) -> bool:
    """Broadcast message to a single client (Issue #315 - extracted).

    Args:
        client: The WebSocket client
        message: The message to send

    Returns:
        True if successful, False if client should be removed
    """
    try:
        if client.client_state == WebSocketState.CONNECTED:
            await client.send_json(message)
            return True
        return False
    except RuntimeError as e:
        logger.debug("WebSocket send failed (client disconnected): %s", e)
        return False
    except Exception as e:
        logger.error("Error broadcasting NPU worker event: %s", e)
        return False


async def _cleanup_disconnected_clients(disconnected_clients: list) -> None:
    """Remove disconnected clients from the global list (Issue #315 - extracted).

    Args:
        disconnected_clients: List of clients to remove
    """
    if not disconnected_clients:
        return

    async with _ws_clients_lock:
        for client in disconnected_clients:
            if client in _npu_worker_ws_clients:
                _npu_worker_ws_clients.remove(client)


def init_npu_worker_websocket():
    """
    Initialize NPU worker WebSocket by subscribing to events.
    Should be called during app startup. Thread-safe.

    Issue #513: Added thread-safe locking for global state modification.
    """
    global _npu_events_subscribed

    # Quick check without lock (optimization)
    if _npu_events_subscribed:
        logger.debug("NPU worker WebSocket events already subscribed")
        return

    # Thread-safe double-checked locking pattern (Issue #513 - race condition fix)
    with _npu_events_lock:
        # Double-check after acquiring lock
        if _npu_events_subscribed:
            logger.debug("NPU worker WebSocket events already subscribed (after lock)")
            return

        try:
            bus = get_event_bus()
            bus.subscribe("npu.worker.status.changed", broadcast_npu_worker_event)
            bus.subscribe("npu.worker.added", broadcast_npu_worker_event)
            bus.subscribe("npu.worker.updated", broadcast_npu_worker_event)
            bus.subscribe("npu.worker.removed", broadcast_npu_worker_event)
            bus.subscribe("npu.worker.metrics.updated", broadcast_npu_worker_event)

            _npu_events_subscribed = True
            logger.info("NPU worker WebSocket event subscriptions initialized")

        except Exception as e:
            logger.error("Failed to subscribe to NPU worker events: %s", e, exc_info=True)
