# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Host selection endpoints for the agent terminal (#744).

Extracted from ``api/agent_terminal.py`` (#14959) the way ``terminal_tools``
was extracted from ``api/terminal.py`` (#185): a sub-router included by the
parent, so every path stays exactly where it was under ``/agent-terminal``.

These endpoints let an agent ask a human which infrastructure host an SSH action
should target, and they own state nothing else in the parent module touches --
the pending-selection store and its lock. That made them the one self-contained
group in a file that had reached its recorded size ceiling.

Ownership (#17057): a request records the owner of the agent session it serves.
Only that owner or an admin can see, answer or cancel it, and a request someone
else owns answers the same 404 as one that does not exist. Choosing a host
decides where another user's agent runs a command, so select and cancel also
need a person signed in interactively (#17042).

The answer is a host id and nothing more: address, port and user name are the
stored host's (#24472), looked up for the signed-in caller in the chat of the
agent session. The answer carries the host's details for an administrator;
otherwise status and id.
"""

import asyncio
import uuid
from datetime import datetime, timezone
from typing import Dict

from fastapi import APIRouter, Depends, HTTPException

from api.agent_terminal_access import get_agent_terminal_service, may_act_for, require_session_access
from api.schemas_system import TerminalHostSelectionRequest
from api.schemas_terminal import (
    AgentTerminalHostSelectionCancelResponse,
    AgentTerminalHostSelectionGetResponse,
    AgentTerminalHostSelectionRequestResponse,
    AgentTerminalHostSelectionSubmitResponse,
    AgentTerminalPendingSelectionsResponse,
)
from api.user_management.human_decider import require_interactive_human
from api.user_ssh_hosts import host_of
from auth_middleware import get_current_user
from autobot_shared.auth.permissions import is_admin_role
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_ssh import DEFAULT_SSH_PORT
from security.secrets_store_errors import SecretsStoreUnavailable

logger = get_logger(__name__)

router = APIRouter(tags=["agent-terminal"])

# In-memory store for pending host selection requests
# In production, this would use Redis for persistence
_pending_host_selections: Dict[str, Dict] = {}
# Issue #10783 C: guard all check-then-act and iterate-while-mutate sequences
_pending_host_selections_lock = asyncio.Lock()

ERR_HOST_NOT_AVAILABLE = "This host is not available to you. Pick one of the hosts in Secrets."
ERR_HOST_WITHOUT_USERNAME = "This host has no user name. Add one to the host in Secrets, then pick it again."
ERR_HOST_WITHOUT_ADDRESS = "This host has no address. Add one to the host in Secrets, then pick it again."
ERR_HOST_WITHOUT_SSH = "This host does not offer SSH. Add the ssh capability to it in Secrets, or pick another host."
ERR_HOSTS_UNREADABLE = "The stored hosts could not be read. Try again."


def _visible_selection(request_id: str, user: dict) -> Dict:
    """The request, or the same 404 whether it is missing or someone else's. Call under the lock."""
    selection = _pending_host_selections.get(request_id)
    if selection is None or not may_act_for(selection.get("owner"), user):
        raise HTTPException(status_code=404, detail=f"Host selection request {request_id} not found")
    return selection


def _pending_selection(request_id: str, user: dict) -> Dict:
    """A visible request that still waits for an answer. Call under the lock."""
    selection = _visible_selection(request_id, user)
    if selection["status"] != "pending_selection":
        raise HTTPException(
            status_code=400,
            detail=f"Host selection request {request_id} is not pending (status: {selection['status']})",
        )
    return selection


def _is_blank(value: object) -> bool:
    """True for anything that is not a string with something in it."""
    return not isinstance(value, str) or not value.strip()


def _lacking_for_ssh(host: Dict) -> str | None:
    """What the stored host lacks for an SSH command, as the sentence to answer with; None when nothing."""
    if _is_blank(host["username"]):
        return ERR_HOST_WITHOUT_USERNAME
    if _is_blank(host["host"]):
        return ERR_HOST_WITHOUT_ADDRESS
    if not isinstance(host["capabilities"], list) or "ssh" not in host["capabilities"]:
        return ERR_HOST_WITHOUT_SSH
    return None


async def _usable_host(user: dict, host_id: str, chat_id: str | None) -> Dict:
    """The stored host *host_id*, when *user* can use it from *chat_id* and it can take an SSH command.

    Stored hosts are an administrator's to use, as on the other host routes. An unknown host and one the
    caller cannot use get the same 404.
    """
    host = None
    if is_admin_role(user.get("role")):
        try:
            host = await asyncio.to_thread(host_of, user, host_id, chat_id)
        except SecretsStoreUnavailable:
            raise HTTPException(status_code=503, detail=ERR_HOSTS_UNREADABLE) from None
    if host is None:
        raise HTTPException(status_code=404, detail=ERR_HOST_NOT_AVAILABLE)
    lacking = _lacking_for_ssh(host)
    if lacking:
        raise HTTPException(status_code=422, detail=lacking)
    return host


@router.post("/host-selection/request", response_model=AgentTerminalHostSelectionRequestResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="request_host_selection",
    error_code_prefix="AGENT_TERMINAL",
)
async def request_host_selection(
    current_user: dict = Depends(get_current_user),
    request: TerminalHostSelectionRequest = None,
    service=Depends(get_agent_terminal_service),
):
    """
    Agent requests host selection for SSH action.

    Issue #744: Requires authenticated user.

    This endpoint creates a pending host selection request that the frontend
    will display to the user. The user selects from available infrastructure
    hosts, and the selection is returned via the /host-selection/{request_id}
    endpoint.

    Flow:
    1. Agent calls POST /host-selection/request with command/purpose
    2. Backend returns request_id with status="pending_selection"
    3. Frontend shows HostSelectionDialog to user
    4. User selects host and calls POST /host-selection/{request_id}/select
    5. Agent polls GET /host-selection/{request_id} to get selection result
    """
    session = await require_session_access(service, request.agent_session_id, current_user)
    request_id = str(uuid.uuid4())

    # Create pending selection request
    async with _pending_host_selections_lock:
        _pending_host_selections[request_id] = {
            "request_id": request_id,
            "agent_session_id": request.agent_session_id,
            "owner": session.owner,  # #17057: who may see, answer or cancel it
            "chat_id": session.conversation_id,  # #24472: the chat whose hosts may answer it
            "command": request.command,
            "purpose": request.purpose,
            "preferred_host_id": request.preferred_host_id,
            "allow_auto_select": request.allow_auto_select,
            "status": "pending_selection",
            "selected_host_id": None,
            "selected_host_name": None,
            "connection_info": None,
            "created_at": datetime.now(tz=timezone.utc).isoformat(),
            "updated_at": None,
        }

    logger.info(f"Host selection requested: {request_id}")

    return {
        "request_id": request_id,
        "status": "pending_selection",
        "message": "Host selection dialog should be shown to user",
    }


@router.get("/host-selection/{request_id}", response_model=AgentTerminalHostSelectionGetResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_host_selection",
    error_code_prefix="AGENT_TERMINAL",
)
async def get_host_selection(
    request_id: str,
    current_user: dict = Depends(get_current_user),
):
    """
    Get the status/result of a host selection request.

    Issue #744: Requires authenticated user.

    Agent polls this endpoint to check if user has made a selection.

    Returns:
    - status: "pending_selection", "selected", or "cancelled"
    - If selected: the host id, and for an administrator the host's name and connection info
    """
    async with _pending_host_selections_lock:
        selection = dict(_visible_selection(request_id, current_user))

    # #24472: stored hosts are an administrator's, so their details are too.
    is_admin = is_admin_role(current_user.get("role"))
    return {
        "request_id": selection["request_id"],
        "status": selection["status"],
        "selected_host_id": selection["selected_host_id"],
        "selected_host_name": selection["selected_host_name"] if is_admin else None,
        "connection_info": selection["connection_info"] if is_admin else None,
        "created_at": selection["created_at"],
        "updated_at": selection["updated_at"],
    }


@router.post("/host-selection/{request_id}/select", response_model=AgentTerminalHostSelectionSubmitResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="submit_host_selection",
    error_code_prefix="AGENT_TERMINAL",
)
async def submit_host_selection(
    request_id: str,
    host_id: str,
    current_user: dict = Depends(get_current_user),
    remember_choice: bool = False,
):
    """
    User submits their host selection.

    Issue #744: Requires authenticated user.

    Called by frontend when user selects a host from the dialog.

    Args:
        request_id: The pending selection request ID
        host_id: Id of a stored host; everything else about it is read from the store (#24472)
        remember_choice: Whether to use this host for future SSH commands
    """
    require_interactive_human(current_user, f"host selection {request_id}")
    async with _pending_host_selections_lock:
        chat_id = _pending_selection(request_id, current_user).get("chat_id")

    host = await _usable_host(current_user, host_id, chat_id)
    connection_info = {
        "host": host["host"],
        "ssh_port": host["ssh_port"] or DEFAULT_SSH_PORT,
        "username": host["username"],
    }

    async with _pending_host_selections_lock:
        # Checked again: the request may have been answered or cancelled while the store was read.
        selection = _pending_selection(request_id, current_user)
        selection["status"] = "selected"
        selection["selected_host_id"] = host["id"]
        selection["selected_host_name"] = host["name"]
        selection["connection_info"] = dict(connection_info)
        selection["updated_at"] = datetime.now(tz=timezone.utc).isoformat()
        selection["remember_choice"] = remember_choice

    logger.info("Host %s selected for request %s", host["id"], request_id)

    return {
        "status": "selected",
        "request_id": request_id,
        "selected_host_id": host["id"],
        "selected_host_name": host["name"],
        "connection_info": connection_info,
    }


@router.post("/host-selection/{request_id}/cancel", response_model=AgentTerminalHostSelectionCancelResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="cancel_host_selection",
    error_code_prefix="AGENT_TERMINAL",
)
async def cancel_host_selection(
    request_id: str,
    current_user: dict = Depends(get_current_user),
):
    """
    User cancels host selection.

    Issue #744: Requires authenticated user.

    Called by frontend when user closes the dialog without selecting.
    """
    require_interactive_human(current_user, f"host selection cancel {request_id}")
    async with _pending_host_selections_lock:
        selection = _pending_selection(request_id, current_user)

        # Mark as cancelled
        selection["status"] = "cancelled"
        selection["updated_at"] = datetime.now(tz=timezone.utc).isoformat()

    logger.info(f"Host selection cancelled for request {request_id}")

    return {
        "status": "cancelled",
        "request_id": request_id,
    }


@router.get("/host-selection", response_model=AgentTerminalPendingSelectionsResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="list_pending_host_selections",
    error_code_prefix="AGENT_TERMINAL",
)
async def list_pending_host_selections(
    current_user: dict = Depends(get_current_user),
):
    """
    List all pending host selection requests.

    Issue #744: Requires authenticated user.

    Frontend uses this to show any pending selection dialogs on page load.
    """
    async with _pending_host_selections_lock:
        pending = [
            {
                "request_id": s["request_id"],
                "command": s["command"],
                "purpose": s["purpose"],
                "created_at": s["created_at"],
            }
            for s in _pending_host_selections.values()
            if s["status"] == "pending_selection" and may_act_for(s.get("owner"), current_user)
        ]

    return {
        "status": "success",
        "pending_count": len(pending),
        "pending_selections": pending,
    }
