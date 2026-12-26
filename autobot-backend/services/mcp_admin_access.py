# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An administrator's chat on the admin-only MCP tools: the current role, and a record of every call (#22474).

The dispatcher's run token names the user a chat turn acts for. Its role claim is never enough here: the role
is read from the account at the time of the call, so a demoted or disabled user is refused.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import HTTPException, Request, status

from autobot_shared.auth.jwt_core import JWTDecodeError, JWTExpiredError
from autobot_shared.auth.permissions import is_admin_role
from autobot_shared.logging_manager import get_logger
from middleware.audit_actor import record_principal
from services.audit.audit import record_committed
from services.audit.taxonomy import AuditAction, AuditCategory, AuditEvent, action_name
from services.run_jwt import run_jwt_principal, validate_run_jwt
from services.run_jwt_bridge_routes import RUN_JWT_BRIDGE_ROUTES

logger = get_logger(__name__)

_NOT_RECORDED = "The tool call could not be recorded; try again"


async def current_role_of(user_id: str) -> Optional[str]:
    """The role the account holds now; None when it may not act or the account store cannot answer."""
    from services.workflow_automation.command_step import current_role  # noqa: PLC0415  (the login lookup)

    try:
        return await current_role(str(user_id))
    except Exception as exc:  # noqa: BLE001 - an unread account is not an administrator
        logger.warning("The account's current role could not be read: %s", type(exc).__name__)
        return None


async def role_for_dispatch(user_id: str, role: str) -> str:
    """The role a chat tool call to an admin-only bridge is judged by: the account's current one.

    ``""`` (no permission at all) when there is no usable account. With authentication off there are no
    accounts to read, and *role* stands.
    """
    from auth_middleware import get_auth_middleware  # noqa: PLC0415  (imports this module)

    if not get_auth_middleware().enable_auth:
        return role
    return await current_role_of(user_id) or ""


async def record_admin_tool(
    user_id: Optional[str],
    tool: str,
    bridge: str,
    outcome: str,
    *,
    session_id: Optional[str] = None,
    run_id: Optional[str] = None,
) -> bool:
    """One committed audit row for a call to an admin-only tool; argument values are never recorded."""
    event = AuditEvent(
        category=AuditCategory.SECURITY,
        action=action_name(AuditAction.MCP_ADMIN_TOOL),
        actor_id=str(user_id or "system"),
        resource_type="mcp_tool",
        resource_id=tool,
        metadata={"bridge": bridge, "run_id": run_id, "chat_session_id": session_id},
        session_id=session_id,
        outcome=outcome,
    )
    return await record_committed(event)


async def _bound_principal(request: Request) -> Optional[Dict[str, Any]]:
    """The principal of a user-bound run token on *request*; None for none, an invalid or an expired one."""
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme != "Bearer" or not token:
        return None
    try:
        principal = run_jwt_principal(await validate_run_jwt(token))
    except (JWTDecodeError, JWTExpiredError, RuntimeError):  # RuntimeError: no run-token secret configured
        return None
    return principal if principal.get("user_bound") else None


async def admit_admin_run(request: Request) -> Optional[Dict[str, Any]]:
    """The user a run token acts for, in the role the account holds now, on a listed bridge route.

    None when there is no such token or no usable account: the caller then answers as for no sign-in. A user
    who is no longer an administrator is returned with that role, so the gate that asked refuses them. Both
    answers are recorded first; an administrator whose call cannot be recorded is refused with 503.
    """
    path = request.url.path
    if path not in RUN_JWT_BRIDGE_ROUTES:
        return None
    if admitted := getattr(request.state, "admin_run_user", None):
        return admitted
    if (principal := await _bound_principal(request)) is None:
        return None
    role = await current_role_of(principal["user_id"])
    allowed = role is not None and is_admin_role(role)
    parts = path.split("/")  # "/api/<bridge>/mcp/<tool>", a listed route
    recorded = await record_admin_tool(
        principal["user_id"],
        parts[-1],
        f"{parts[2]}_mcp",
        "success" if allowed else "denied",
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
