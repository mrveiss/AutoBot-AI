# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An administrator's chat on the admin-only MCP tools: the current role, and a record of every call (#22474).

The dispatcher's run token names the user a chat turn acts for. Its role claim is never enough here: the role
is read from the account at the time of the call, so a demoted or disabled user is refused. A token is good for
the one bridge tool it was minted for.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from dataclasses import replace
from json import JSONDecodeError
from typing import Any, Awaitable, Callable, Dict, Optional

import aiohttp
from fastapi import HTTPException, Request, status

from auth_service_opt_in import warn_if_key_without_session
from autobot_shared.auth.jwt_core import JWTDecodeError, JWTExpiredError
from autobot_shared.auth.permissions import is_admin_role
from autobot_shared.logging_manager import get_logger
from middleware.audit_actor import record_principal
from services.audit import audit as audit_store
from services.audit.outcome import record_audit_outcome
from services.audit.taxonomy import AuditAction, AuditCategory, AuditEvent, action_name
from services.mcp_tool_routes import (
    ADMIN_GATED_BRIDGES,
    WRITE_REFUSAL,
    closed_to_chat,
    invalid_arguments_text,
    run_agent_id,
    run_task_id,
    tool_endpoint,
)
from services.run_jwt import run_jwt_principal, validate_run_jwt
from services.run_jwt_bridge_routes import RUN_JWT_BRIDGE_ROUTES

logger = get_logger(__name__)

_NOT_RECORDED = "The tool call could not be recorded; try again"
_ROLE_GONE = "Permission denied: the caller may no longer use this tool"


async def current_role_of(user_id: str) -> Optional[str]:
    """The role the account holds now; None when it may not act or the account store cannot answer."""
    from services.workflow_automation.command_step import current_role  # noqa: PLC0415  (the login lookup)

    try:
        return await current_role(str(user_id))
    except Exception as exc:  # noqa: BLE001 - an unread account is not an administrator
        logger.warning("The account's current role could not be read: %s", type(exc).__name__)
        return None


async def administrator_now(user_id: Optional[str]) -> bool:
    """Whether the account *user_id* is an administrator at this moment: what ``check_admin_permission`` asks.

    With authentication off there are no accounts to read, and every caller is one.
    """
    from auth_middleware import get_auth_middleware  # noqa: PLC0415  (imports this module)

    if not get_auth_middleware().enable_auth:
        return True
    current = await current_role_of(user_id) if user_id else None
    return current is not None and is_admin_role(current)


def names_an_account(user_id: Optional[str]) -> bool:
    """Whether *user_id* is an id :func:`administrator_now` can check: an account id.

    With authentication off there are no accounts to read, and any id will do.
    """
    from auth_middleware import get_auth_middleware  # noqa: PLC0415  (imports this module)

    if user_id is None:
        return False
    if not get_auth_middleware().enable_auth:
        return True
    try:
        uuid.UUID(user_id)
    except ValueError:
        return False
    return True


async def role_for_dispatch(user_id: Optional[str], role: str, bridge: str, tool: str) -> str:
    """The role a chat tool call to an admin-only bridge is judged by; it never exceeds the turn's *role*.

    A tool closed to chat gets ``""`` (no permission at all) in every mode. Otherwise *role* stands only when
    it is an administrator's, a verified user is named and that account is an administrator now. With
    authentication off there are no accounts to read, and *role* stands.
    """
    from auth_middleware import get_auth_middleware  # noqa: PLC0415  (imports this module)

    if closed_to_chat(bridge, tool):
        return ""
    if not get_auth_middleware().enable_auth:
        return role
    return role if is_admin_role(role) and await administrator_now(user_id) else ""


async def refusal_at_send(user_id: Optional[str], role: str, bridge: str, tool: str) -> Optional[dict]:
    """Asked again when a queued worker call is about to be sent: the refusal, or None while *role* still stands."""
    if bridge not in ADMIN_GATED_BRIDGES or await role_for_dispatch(user_id, role, bridge, tool):
        return None
    return {"success": False, "result": _ROLE_GONE, "bridge": bridge, "denied": True}


def _admin_tool_event(
    user_id: Optional[str],
    tool: str,
    bridge: str,
    outcome: str,
    *,
    session_id: Optional[str] = None,
    run_id: Optional[str] = None,
) -> AuditEvent:
    """The audit row of a call to an admin-only tool; argument values are never recorded."""
    return AuditEvent(
        category=AuditCategory.SECURITY,
        action=action_name(AuditAction.MCP_ADMIN_TOOL),
        actor_id=str(user_id or "system"),
        resource_type="mcp_tool",
        resource_id=tool,
        metadata={"bridge": bridge, "run_id": run_id, "chat_session_id": session_id},
        session_id=session_id,
        outcome=outcome,
    )


async def record_admin_tool(user_id: Optional[str], tool: str, bridge: str, outcome: str, **ids: Optional[str]) -> bool:
    """Commit one row (*ids*: ``session_id``, ``run_id``); whether it was written."""
    return await audit_store.record_committed(_admin_tool_event(user_id, tool, bridge, outcome, **ids))


def _succeeded(result: dict) -> bool:
    """Whether a dispatch result is a success; a tool that answers with its own failure body is not one."""
    body = result.get("result")
    refused = isinstance(body, dict) and (body.get("success") is False or body.get("status") == "error")
    return bool(result.get("success")) and not refused


async def recorded_call(
    user_id: Optional[str],
    tool: str,
    bridge: str,
    session_id: Optional[str],
    call: Callable[[], Awaitable[dict]],
) -> dict:
    """Run *call* on an admin-only tool between two records: ``admitted`` before it, its outcome after.

    A call that cannot be recorded first does not run. The outcome is recorded also when *call* raises or is
    cancelled. A call that may have run but gave no result back is ``unknown``, not ``failure`` (#22474).
    The outcome names the ``admitted`` row by ``attempt_id``. If it cannot be written, that id and the outcome
    are logged under ``OUTCOME_MISSING_MARKER``; the answer stays as it is, for the tool has already run.
    """
    admitted = _admin_tool_event(user_id, tool, bridge, "admitted", session_id=session_id)
    if not await audit_store.record_committed(admitted):
        return {"success": False, "result": _NOT_RECORDED, "bridge": bridge}
    outcome = "failure"
    try:
        result = await call()
        outcome = "success" if _succeeded(result) else "unknown" if result.get("may_have_run") else "failure"
        outcome = "denied" if result.get("denied") else outcome  # refused after it was admitted
        return result
    except asyncio.CancelledError:
        outcome = "cancelled"
        raise
    finally:
        await asyncio.shield(record_audit_outcome(replace(admitted, occurred_at=time.time()), outcome))


def _lost_after_sending(exc: BaseException) -> bool:
    """Whether *exc* from a bridge request leaves open that the tool ran: the request may have been sent."""
    if isinstance(exc, (aiohttp.ClientConnectorError, aiohttp.ConnectionTimeoutError)):
        return False  # no connection was made
    lost = (TimeoutError, ConnectionError, aiohttp.ClientConnectionError, aiohttp.ClientPayloadError)
    return isinstance(exc, (*lost, aiohttp.ContentTypeError, JSONDecodeError))  # or a reply that cannot be read


def bridge_call_failure(bridge: str, exc: BaseException) -> dict:
    """The dispatch result of a bridge request that raised *exc*: its kind, never its text."""
    message = f"Bridge call failed: {type(exc).__name__}"
    failed = {"success": False, "result": message, "bridge": bridge}
    if not _lost_after_sending(exc):
        return failed
    return {**failed, "result": f"{message}; the call may have run", "may_have_run": True}


def _refused_arguments(tool: str, body: str) -> str:
    """The fields a 422 *body* names, as a worker words them; empty when the body cannot be read."""
    try:
        locations = [error["loc"][1:] for error in json.loads(body)["detail"]]  # the first part says "body"
    except (ValueError, KeyError, TypeError):
        return ""
    return f": {invalid_arguments_text(tool, locations)}" if locations else ""


def bridge_refusal(bridge: str, tool: str, status_code: int, body: str) -> dict:
    """The dispatch result of a bridge that answered with an error: its status, and for a 422 the refused fields.

    The body is only logged.
    """
    logger.error("MCPDispatcher: bridge %s returned %s for tool %s: %s", bridge, status_code, tool, body[:200])
    fixed = f": {WRITE_REFUSAL}" if WRITE_REFUSAL in body else ""  # the one fixed text passed on
    if status_code == status.HTTP_422_UNPROCESSABLE_CONTENT:
        fixed = _refused_arguments(tool, body) or fixed
    return {"success": False, "result": f"Bridge {bridge} returned {status_code}{fixed}", "bridge": bridge}


def _token_tool(principal: Dict[str, Any], path: str) -> Optional[str]:
    """The tool *principal*'s token was minted for, when *path* (``/api/<bridge>/mcp/<route>``) is its route."""
    name = path.split("/")[2]
    tool = str(principal.get("task_id", "")).partition(":")[2]
    matches = (
        principal.get("task_id") == run_task_id(tool)
        and principal.get("agent_id") == run_agent_id(f"{name}_mcp")
        and tool_endpoint(f"/api/{name}/mcp/tools", tool) == path
    )
    return tool if matches else None


async def run_token_principal(request: Request) -> Optional[Dict[str, Any]]:
    """The principal of a run token on *request*; None for none, an invalid or an expired one."""
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme != "Bearer" or not token:
        return None
    try:
        return run_jwt_principal(await validate_run_jwt(token))
    except (JWTDecodeError, JWTExpiredError, RuntimeError):  # RuntimeError: no run-token secret configured
        return None


async def _closed_to_run_token(request: Request) -> bool:
    """Whether a run token asks for the route of a tool closed to chat, whoever the gate would take it for.

    With authentication off the gate admits the request without reading the token, so this is asked first.
    """
    parts = request.url.path.split("/")  # "/api/<bridge>/mcp/<route>"
    if len(parts) != 5 or parts[3] != "mcp" or not closed_to_chat(f"{parts[2]}_mcp", parts[4]):
        return False
    if (principal := await run_token_principal(request)) is None:
        return False
    await record_admin_tool(
        principal.get("user_id"),
        parts[4],
        f"{parts[2]}_mcp",
        "denied",
        session_id=principal.get("chat_session_id"),
        run_id=principal["run_id"],
    )
    return True


async def admit_admin_run(request: Request) -> Optional[Dict[str, Any]]:
    """The user a run token acts for, in the role the account holds now, on a listed bridge route.

    None when there is no such token or no usable account, or the token is for another tool, or the tool is
    closed to chat: the caller then answers as for no sign-in. A user who is no longer an administrator is
    returned with that role, so the gate that asked refuses them. Every answer about a token's user is recorded
    first; an administrator whose call cannot be recorded is refused with 503.
    """
    path = request.url.path
    if path not in RUN_JWT_BRIDGE_ROUTES:
        return None
    if admitted := getattr(request.state, "admin_run_user", None):
        return admitted
    principal = await run_token_principal(request)
    if principal is None or not principal.get("user_bound"):
        return None
    bridge = f"{path.split('/')[2]}_mcp"
    tool = _token_tool(principal, path)
    usable = tool is not None and not closed_to_chat(bridge, tool)
    role = await current_role_of(principal["user_id"]) if usable else None
    allowed = role is not None and is_admin_role(role)
    recorded = await record_admin_tool(
        principal["user_id"],
        tool or path.rsplit("/", 1)[1],
        bridge,
        "admitted" if allowed else "denied",
        session_id=principal.get("chat_session_id"),
        run_id=principal["run_id"],
    )
    if allowed and not recorded:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_NOT_RECORDED)
    if role is None:
        return None
    user = {**principal, "username": principal["user_id"], "role": role}
    record_principal(request, user)
    request.state.admin_run_user = user
    return user


async def admin_gate_caller(
    request: Request, signed_in: Callable[[Request], Awaitable[Optional[Dict[str, Any]]]]
) -> Optional[Dict[str, Any]]:
    """Whom ``check_admin_permission`` judges: the signed-in human, else the administrator a chat run acts for.

    Nobody for a run token on the route of a tool closed to chat. *signed_in* is the gate's own lookup (a
    pre-password-change JWT is 401 there). A service key sent with neither is logged.
    """
    if await _closed_to_run_token(request):
        return None
    user = await signed_in(request) or await admit_admin_run(request)
    if not user:
        warn_if_key_without_session(request)
    return user
