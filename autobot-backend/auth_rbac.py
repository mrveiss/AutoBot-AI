# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Role-Based Access Control (RBAC) Permission System for AutoBot API

This module provides fine-grained permission control for API endpoints through
FastAPI dependencies. ``require_permission`` / ``require_any_permission`` are the
shared gate's (``autobot_shared.auth.permission_gate``, #18263), re-exported;
``require_role`` stays here and audits through SecurityLayer.

Issue #744: Phase 6 - RBAC permission decorators for API endpoints.
Issue #6511: Permission/Role/ROLE_PERMISSIONS moved to autobot_shared.auth.permissions
             for cross-service consistency.  This module re-exports them so all
             existing callers (``from auth_rbac import Permission``) continue to work.

Usage:
    from auth_rbac import require_permission, require_role, Permission

    @router.get("/admin/users")
    async def list_users(
        caller: dict = Depends(require_permission(Permission.ADMIN_USERS_READ)),
    ):
        ...

    @router.post("/analytics/export")
    async def export_analytics(
        current_user: dict = Depends(get_current_user),
        _: bool = Depends(require_role("admin", "analyst")),
    ):
        ...
"""

from typing import Callable, List

from fastapi import Depends, Request

from auth_middleware import check_admin_permission, get_current_user, resolve_human_user
from autobot_shared.auth.mcp_tool_permissions import required_permission
from autobot_shared.auth.permission_gate import PermissionGate
from autobot_shared.auth.permissions import (  # noqa: F401 — re-exported for callers
    ADMIN_ROLES,
    ROLE_PERMISSIONS,
    Permission,
    Role,
    is_admin_role,
    role_value,
)
from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.repeat_grouping import RepeatGrouper
from autobot_shared.singleton_factory import lazy_singleton
from security_layer import SecurityLayer
from utils.catalog_http_exceptions import raise_auth_error

logger = get_logger(__name__)

_get_security_layer = lazy_singleton(SecurityLayer)

# #12717/#12786: ADMIN_ROLES and is_admin_role() now live in
# autobot_shared.auth.permissions, beside the Role enum whose gap they cover.
# They moved because auth_middleware needs the same answer, and importing them
# from here would close a cycle -- this module already imports auth_middleware.
# Both are re-exported above so existing ``from auth_rbac import is_admin_role``
# callers keep working.


async def _request_caller(request: Request) -> dict | None:
    """The authenticated caller of *request*, or None: the backend's caller for the shared gate.

    The canonical resolution, so a token revoked by a password change is 401 here too (#18688).
    """
    return await resolve_human_user(request)


def _wire_rbac() -> None:
    """Import this service's RBAC shim, which calls ``configure_rbac`` (DB grants, deny audit)."""
    import user_management.middleware.rbac_middleware  # noqa: F401, PLC0415


# The one shared gate (#18263). The decision is ``autobot_shared.auth.permission_evaluator``
# (ROLE_PERMISSIONS UNION DB custom-role grants, AND API-key scope narrowing); a denial is
# audited through the shared RBAC audit writer and answered 403, a missing caller 401. The
# string-accepting forms that lived here, and their SecurityLayer-defaults grant source,
# are retired; the decision changes are tabulated on #18263.
_permission_gate = PermissionGate(_request_caller, wire_rbac=_wire_rbac)
require_permission = _permission_gate.require_permission
require_any_permission = _permission_gate.require_any_permission


#: ``/mcp/<name>`` routes that list or describe and run no tool; each keeps its own sign-in rule.
_MCP_NON_TOOL_ROUTES = frozenset({"health", "prompts", "resources", "schema", "tools"})


def _routed_mcp_tool(request: Request, non_tools: frozenset[str]) -> str | None:
    """The tool a ``/mcp/<tool>`` route runs, or None for any other route."""
    parts = getattr(request.scope.get("route"), "path", "").rstrip("/").split("/")
    if len(parts) < 2 or parts[-2] != "mcp" or parts[-1] in non_tools:
        return None
    return parts[-1]


async def _enforce_mcp_tool(request: Request, tool: str, resolve_caller) -> None:
    """403 for an undeclared tool; otherwise the caller *resolve_caller* finds must hold its permission."""
    permission = required_permission(tool)
    if permission is None:
        raise_auth_error("AUTH_0003", f"MCP tool {tool} has no declared permission")
    await _permission_gate.enforce(request, await resolve_caller(request), (permission,))


async def _mcp_caller(request: Request) -> dict | None:
    """A signed-in person, or the administrator whose chat run this is (#22474)."""
    from services.mcp_admin_access import admit_admin_run  # noqa: PLC0415  (imports auth modules)

    return await _request_caller(request) or await admit_admin_run(request)


async def check_mcp_tool_permission(request: Request) -> None:
    """Router dependency for a bridge's ``/mcp/<tool>`` routes: the caller holds the tool's permission (#19087).

    The permission is read from ``mcp_tool_permissions.TOOL_PERMISSIONS`` (the SSOT), never named per route. An
    undeclared tool is refused, as the dispatcher refuses it (#14523). Routes outside ``/mcp/<tool>`` (and the
    ``/mcp/tools`` listing) pass; the router's own gate still applies to them.
    """
    if tool := _routed_mcp_tool(request, frozenset({"tools"})):
        await _enforce_mcp_tool(request, tool, _mcp_caller)


async def check_dispatched_tool_permission(request: Request) -> None:
    """The same gate for a signed-in bridge the chat dispatcher calls over HTTP (#18122).

    The caller is resolved as the routes themselves resolve it, so the dispatcher's user-bound run JWT counts;
    the human-only resolver would 401 every chat tool call. The discovery and health routes are not tools.
    """
    if tool := _routed_mcp_tool(request, _MCP_NON_TOOL_ROUTES):
        await _enforce_mcp_tool(request, tool, get_current_user)


async def check_admin_mcp_tool_permission(request: Request, _admin: bool = Depends(check_admin_permission)) -> None:
    """The admin-role gate (a sub-dependency), then the tool's declared permission (#19087)."""
    await check_mcp_tool_permission(request)


#: One role_denied record per user and route per window; the next record counts the repeats (#16333).
_UNMATCHED_ROUTE = "<unmatched>"
_DENIALS = RepeatGrouper(env_int_clamped("AUTOBOT_ROLE_DENIED_AUDIT_WINDOW_S", 300, 1, 86400))


def audit_role_denied(user_data: dict, allowed_roles: List[str], user_role: str, request: Request) -> None:
    """Record a refused role check; every admin gate writes the same row (#16333).

    Grouped per user, role and route template, so a non-admin repeating a request can't flood the log.
    An unmatched route groups under one constant: the raw path is caller-chosen and would fill the tracker.
    Repeats ride on the next row of the same key; a burst followed by silence shows as its first row (#20787).
    """
    user = user_data.get("username", "unknown")
    route = getattr(request.scope.get("route"), "path", None) or _UNMATCHED_ROUTE
    repeats = _DENIALS.repeats_to_record((user, user_role, route))
    if repeats is None:
        return
    _get_security_layer().audit_log(
        action="role_denied",
        user=user,
        outcome="denied",
        details={
            "roles_required": allowed_roles,
            "user_role": user_role,
            "endpoint": str(request.url.path),  # the first path of the window
            "route": route,  # what the row groups: every path of this template (#20787)
            "repeats_since_last_record": repeats,
        },
    )


def _deny_role_access(user_data: dict, allowed_roles: List[str], user_role: str, request: Request) -> None:
    """
    Log denied role access and raise auth error. Issue #620.

    Args:
        user_data: User data dict
        allowed_roles: List of allowed role strings
        user_role: User's actual role
        request: FastAPI request object

    Raises:
        HTTPException via raise_auth_error
    """
    audit_role_denied(user_data, allowed_roles, user_role, request)
    raise_auth_error(
        "AUTH_0003",
        f"One of roles {allowed_roles} required for this operation",
    )


def require_role(*roles: Role | str) -> Callable:
    """
    FastAPI dependency that requires one of the specified roles.

    Usage:
        @router.get("/admin/users")
        async def list_users(
            current_user: dict = Depends(get_current_user),
            _: bool = Depends(require_role(Role.ADMIN, Role.OPERATOR)),
        ):
            ...

    Args:
        *roles: The allowed roles

    Returns:
        FastAPI dependency function

    Issue #744: RBAC role decorator for API endpoints.
    """

    async def dependency(request: Request) -> bool:
        """Check role and return True or raise error; a revoked JWT is 401 (#18688)."""
        user_data = await resolve_human_user(request)
        if not user_data:
            raise_auth_error("AUTH_0002", "Authentication required")

        # role_value(), not a hand-rolled isinstance ladder: it is the same
        # decision, in one place, and it rejects a member of a *different* role
        # vocabulary instead of lowercasing it into this one (#14944, #14024).
        # A str-mixin enum answers `.lower()` with its value, so the old ladder
        # would have admitted MembershipRole.ADMIN as a platform admin.
        user_role = role_value(user_data.get("role")).lower()
        allowed_roles = [role_value(r).lower() for r in roles]

        if user_role not in allowed_roles:
            _deny_role_access(user_data, allowed_roles, user_role, request)

        return True

    return dependency


# Pre-built dependencies for common permission checks (Issue #744), on the shared gate.
check_analytics_permission = require_permission(Permission.ANALYTICS_VIEW)
check_analytics_admin_permission = require_permission(Permission.ANALYTICS_MANAGE)
check_knowledge_read_permission = require_permission(Permission.KNOWLEDGE_READ)
check_knowledge_write_permission = require_permission(Permission.KNOWLEDGE_WRITE)
check_agent_execute_permission = require_permission(Permission.AGENT_EXECUTE)
check_shell_execute_permission = require_permission(Permission.SHELL_EXECUTE)
