# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The workflow automation WebSocket, authenticated and owner-scoped (#17009).

Moved out of ``routes.py``. That endpoint accepted before any check, not even the
Origin header. It let any caller write its socket over another session's slot, and
it ran ``automation_control`` (pause, resume, cancel, approve_step, skip_step) on
**any** workflow in the process.

- The caller is authenticated before the socket is accepted (``open_authenticated_ws``).
- The session slot is claimed for that user. Another user's live slot is refused,
  and a disconnect frees only the caller's own socket.
- ``automation_control`` runs only for an admin or the workflow's recorded owner, the principal
  ``resolve_principal_id`` gave its creator (#17014, #21655); a username never matches.
"""

import json

from fastapi import WebSocket

from api.ws_security import open_authenticated_ws
from autobot_shared.client_disconnect import PEER_CLOSED_ERRORS, log_client_disconnect
from autobot_shared.logging_manager import get_logger

from .models import WorkflowControlRequest
from .workflow_ownership import is_owner_or_admin

logger = get_logger(__name__)


def may_control(manager, workflow_id: str, user: dict) -> bool:
    """Whether *user* may steer *workflow_id*: an admin, or the owner the workflow records."""
    return is_owner_or_admin(manager.active_workflows.get(workflow_id), user)


async def serve_workflow_socket(websocket: WebSocket, session_id: str, manager) -> None:
    """Authenticate, claim the session slot, then relay the caller's control messages."""
    messenger = manager.messenger
    user = await open_authenticated_ws(websocket)
    if user is None:
        return
    if not messenger.claim_session(session_id, websocket, user.get("username"), user):
        await websocket.close(code=1008, reason="Session belongs to another user")
        return
    try:
        while True:
            message = json.loads(await websocket.receive_text())
            if message.get("type") == "automation_control":
                await _control(websocket, manager, message, user)
    except PEER_CLOSED_ERRORS as disconnect:
        log_client_disconnect(logger, disconnect, "serve_workflow_socket")
    except Exception as e:
        logger.error("WebSocket error for session %s: %s", session_id, e)
    finally:
        messenger.release_session(session_id, websocket)


async def _control(websocket: WebSocket, manager, message: dict, user: dict) -> None:
    """Apply one ``automation_control`` message, if the caller may steer that workflow."""
    workflow_id, action = message.get("workflow_id"), message.get("action")
    if not (workflow_id and action):
        return
    if not may_control(manager, workflow_id, user):
        logger.warning("Refused %s: %s on workflow %s", user.get("username"), action, workflow_id)
        await _refuse(websocket, workflow_id, action, "not_admin_or_owner")
        return
    try:
        await manager.handle_workflow_control(WorkflowControlRequest(workflow_id=workflow_id, action=action))
    except Exception:
        # A stale or failed control is this message's failure, not the socket's: the notices go on (#24505).
        # Nothing here reads or writes the socket, so no disconnect is caught.
        logger.exception("Control %s on workflow %s failed", action, workflow_id)
        await _refuse(websocket, workflow_id, action, "failed")


async def _refuse(websocket: WebSocket, workflow_id: str, action: str, reason: str) -> None:
    """Tell the sender its control did not happen; *reason* is a fixed code, never an error text."""
    await websocket.send_json(
        {"type": "automation_control_refused", "workflow_id": workflow_id, "action": action, "reason": reason}
    )
