# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
FastAPI router for Redis MCP Bridge.

Issue #2511: Provides /api/redis/mcp/tools listing and per-tool POST endpoints.
Integrates RBAC filtering and routes to the appropriate handler module.
"""

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from api.redis_mcp.data_access import (
    handle_redis_delete,
    handle_redis_get,
    handle_redis_hget,
    handle_redis_hgetall,
    handle_redis_hset,
    handle_redis_lpush,
    handle_redis_lrange,
    handle_redis_rpush,
    handle_redis_scan_keys,
    handle_redis_set,
    handle_redis_ttl,
    handle_redis_type,
    handle_redis_xadd,
    handle_redis_xrange,
    handle_redis_zrange,
)
from api.redis_mcp.ops_intelligence import (
    handle_redis_client_list,
    handle_redis_dbsize,
    handle_redis_memory_stats,
    handle_redis_server_info,
    handle_redis_slowlog,
    handle_redis_stream_health,
)
from api.redis_mcp.rbac import (
    GRANT_REQUIRED_TOOLS,
    INDEX_ARG,
    ToolAccess,
    check_tool_permission,
    get_tool_access,
    is_agent_index,
    is_restricted_database,
    read_keys,
    requires_grant,
    validate_key_namespace,
    validate_read_scope,
)
from api.redis_mcp.tools import get_all_tools
from api.redis_mcp.vector_search import (
    handle_redis_hybrid_search,
    handle_redis_vector_create_index,
    handle_redis_vector_index_info,
    handle_redis_vector_search,
)
from auth_middleware import get_auth_middleware, get_current_user
from autobot_shared.auth.permissions import is_admin_role
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_management.types import DATABASE_MAPPING
from autobot_shared.ssot_constants import QueryDefaults
from knowledge.root_read import VERIFIED_AUTH_METHODS
from services.mcp_approval_grant import GRANT_HEADER, GRANT_SESSION_HEADER, redeem_grant
from type_defs.common import Metadata

logger = get_logger(__name__)

# Valid database names for parameter validation (#2511)
_VALID_DATABASES = frozenset(DATABASE_MAPPING.keys())

router = APIRouter(
    tags=["redis_mcp", "mcp"],
)


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------


class RedisToolCallRequest(BaseModel):
    """Generic tool call request for dispatch endpoint."""

    tool_name: str = ""
    arguments: Dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Tool listing endpoint
# ---------------------------------------------------------------------------


@router.get("/mcp/tools")
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_redis_mcp_tools",
    error_code_prefix="REDIS_MCP",
)
async def get_redis_mcp_tools(
    current_user: dict = Depends(get_current_user),
) -> List[dict]:
    """List all Redis MCP tools available to the current user."""
    is_admin = _is_admin(current_user) or _registry_without_sign_in(current_user)
    all_tools = get_all_tools()
    # Filter out tools blocked for this role
    visible = []
    for tool in all_tools:
        allowed, _ = check_tool_permission(tool.name, is_admin)
        if allowed:
            visible.append(tool.model_dump())
    return visible


async def _has_server_grant(
    http_request: Optional[Request], tool_name: str, args: Dict[str, Any], current_user: dict
) -> bool:
    """Whether the request carries the dispatcher's single-use grant for exactly this call, user and session (#23347).

    A tool argument never counts: ``approved`` in *args* is the model's to set, so it is not read here. The grant
    is spent by this check, so a replay of the same header is refused. The caller runs it last, after the
    namespace and database validation, so a refused call does not burn the grant.
    """
    if http_request is None:
        return False
    return await redeem_grant(
        http_request.headers.get(GRANT_HEADER),
        tool_name,
        args,
        user_id=current_user.get("user_id"),
        session_id=http_request.headers.get(GRANT_SESSION_HEADER),
    )


def _approval_required_result(tool_name: str, args: Dict[str, Any]) -> Metadata:
    return {
        "status": "approval_required",
        "tool": tool_name,
        "message": (
            f"Tool '{tool_name}' is a destructive operation that is not available on this route "
            "unless a person approved this exact call."
        ),
        "arguments": args,
    }


# ---------------------------------------------------------------------------
# Unified dispatch endpoint
# ---------------------------------------------------------------------------


@router.post("/mcp/call")
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="call_redis_mcp_tool",
    error_code_prefix="REDIS_MCP",
)
async def call_redis_mcp_tool(
    request: RedisToolCallRequest,
    current_user: dict = Depends(get_current_user),
    http_request: Request = None,  # injected by FastAPI; None only for a direct call, which then has no grant
) -> Metadata:
    """Dispatch a Redis MCP tool call with RBAC enforcement."""
    tool_name = request.tool_name
    args = request.arguments
    is_admin = _is_admin(current_user)

    # RBAC check
    allowed, error_msg = check_tool_permission(tool_name, is_admin)
    if not allowed:
        raise HTTPException(status_code=403, detail=error_msg)

    access = get_tool_access(tool_name, is_admin)
    scoped = _validate_write_keys(tool_name, args, current_user, is_admin, access)

    # Database parameter validation (#2511)
    db = args.get("database")
    if db and db not in _VALID_DATABASES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid database '{db}'. Valid: {sorted(_VALID_DATABASES)}",
        )

    # Raw reads: confine non-admins, audit admin reads of user-content databases (#21605)
    await _enforce_read_scope(tool_name, scoped, current_user, is_admin, access)

    # Route to handler
    handler = _TOOL_HANDLERS.get(tool_name)
    if handler is None:
        raise HTTPException(status_code=400, detail=f"Unknown Redis MCP tool: {tool_name}")

    # Approval gate (Issue #2622, #23347): a delete by ANY caller passes only with the server-stamped grant.
    if requires_grant(tool_name, access) and not await _has_server_grant(http_request, tool_name, args, current_user):
        return _approval_required_result(tool_name, args)
    return await handler(args)


# ---------------------------------------------------------------------------
# Per-tool POST endpoints (for MCP registry endpoint pattern)
# ---------------------------------------------------------------------------


@router.post("/mcp/{tool_name}")
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="redis_mcp_tool_endpoint",
    error_code_prefix="REDIS_MCP",
)
async def redis_mcp_tool_endpoint(
    tool_name: str,
    request: RedisToolCallRequest,
    current_user: dict = Depends(get_current_user),
    http_request: Request = None,  # injected by FastAPI; None only for a direct call, which then has no grant
) -> Metadata:
    """Individual tool endpoint for MCP registry compatibility."""
    request.tool_name = tool_name
    return await call_redis_mcp_tool(request, current_user, http_request)


# ---------------------------------------------------------------------------
# Handler dispatch table
# ---------------------------------------------------------------------------


async def _wrap_data_get(args: dict) -> Metadata:
    return await handle_redis_get(key=args["key"], database=args.get("database", "main"))


async def _wrap_data_set(args: dict) -> Metadata:
    return await handle_redis_set(
        key=args["key"],
        value=args["value"],
        ttl=args.get("ttl"),
        database=args.get("database", "main"),
    )


async def _wrap_data_delete(args: dict) -> Metadata:
    return await handle_redis_delete(keys=args["keys"], database=args.get("database", "main"))


async def _wrap_data_hget(args: dict) -> Metadata:
    return await handle_redis_hget(
        key=args["key"],
        field=args["field"],
        database=args.get("database", "main"),
    )


async def _wrap_data_hgetall(args: dict) -> Metadata:
    return await handle_redis_hgetall(key=args["key"], database=args.get("database", "main"))


async def _wrap_data_hset(args: dict) -> Metadata:
    return await handle_redis_hset(
        key=args["key"],
        mapping=args["mapping"],
        database=args.get("database", "main"),
    )


async def _wrap_data_lrange(args: dict) -> Metadata:
    return await handle_redis_lrange(
        key=args["key"],
        start=args.get("start", 0),
        stop=args.get("stop", -1),
        database=args.get("database", "main"),
    )


async def _wrap_data_lpush(args: dict) -> Metadata:
    return await handle_redis_lpush(
        key=args["key"],
        values=args["values"],
        ttl=args.get("ttl"),
        database=args.get("database", "main"),
    )


async def _wrap_data_rpush(args: dict) -> Metadata:
    return await handle_redis_rpush(
        key=args["key"],
        values=args["values"],
        ttl=args.get("ttl"),
        database=args.get("database", "main"),
    )


async def _wrap_data_zrange(args: dict) -> Metadata:
    return await handle_redis_zrange(
        key=args["key"],
        start=args.get("start", 0),
        stop=args.get("stop", -1),
        withscores=args.get("withscores", False),
        database=args.get("database", "main"),
    )


async def _wrap_data_xrange(args: dict) -> Metadata:
    return await handle_redis_xrange(
        key=args["key"],
        start=args.get("start", "-"),
        end=args.get("end", "+"),
        count=args.get("count"),
        database=args.get("database", "main"),
    )


async def _wrap_data_xadd(args: dict) -> Metadata:
    return await handle_redis_xadd(
        key=args["key"],
        fields=args["fields"],
        maxlen=args.get("maxlen"),
        ttl=args.get("ttl"),
        database=args.get("database", "main"),
    )


async def _wrap_data_scan_keys(args: dict) -> Metadata:
    return await handle_redis_scan_keys(
        pattern=args.get("pattern", "*"),
        count=args.get("count", 100),
        database=args.get("database", "main"),
    )


async def _wrap_data_type(args: dict) -> Metadata:
    return await handle_redis_type(key=args["key"], database=args.get("database", "main"))


async def _wrap_data_ttl(args: dict) -> Metadata:
    return await handle_redis_ttl(key=args["key"], database=args.get("database", "main"))


async def _wrap_vector_create_index(args: dict) -> Metadata:
    return await handle_redis_vector_create_index(
        index_name=args.get("index_name", "idx:agent_memory"),
        prefix=args.get("prefix", "autobot:agent:memory:"),
        vector_field=args.get("vector_field", "embedding"),
        dimensions=args.get("dimensions", 1536),
        distance_metric=args.get("distance_metric", "COSINE"),
        extra_fields=args.get("extra_fields"),
        database=args.get("database", "memory"),
    )


async def _wrap_vector_search(args: dict) -> Metadata:
    return await handle_redis_vector_search(
        query_vector=args.get("query_vector"),
        query_text=args.get("query_text"),
        index_name=args.get("index_name", "idx:agent_memory"),
        top_k=args.get("top_k", QueryDefaults.DEFAULT_TOP_K),
        return_fields=args.get("return_fields"),
        database=args.get("database", "memory"),
    )


async def _wrap_hybrid_search(args: dict) -> Metadata:
    return await handle_redis_hybrid_search(
        query_vector=args.get("query_vector"),
        query_text=args.get("query_text"),
        filter_expression=args.get("filter_expression", ""),
        index_name=args.get("index_name", "idx:agent_memory"),
        top_k=args.get("top_k", QueryDefaults.DEFAULT_TOP_K),
        return_fields=args.get("return_fields"),
        database=args.get("database", "memory"),
    )


async def _wrap_vector_index_info(args: dict) -> Metadata:
    return await handle_redis_vector_index_info(
        index_name=args.get("index_name", "idx:agent_memory"),
        database=args.get("database", "memory"),
    )


async def _wrap_ops_server_info(args: dict) -> Metadata:
    return await handle_redis_server_info(
        section=args.get("section"),
        database=args.get("database", "main"),
    )


async def _wrap_ops_dbsize(args: dict) -> Metadata:
    return await handle_redis_dbsize(database=args.get("database", "main"))


async def _wrap_ops_memory_stats(args: dict) -> Metadata:
    return await handle_redis_memory_stats(database=args.get("database", "main"))


async def _wrap_ops_stream_health(args: dict) -> Metadata:
    return await handle_redis_stream_health(key=args["key"], database=args.get("database", "main"))


async def _wrap_ops_client_list(args: dict) -> Metadata:
    return await handle_redis_client_list(database=args.get("database", "main"))


async def _wrap_ops_slowlog(args: dict) -> Metadata:
    return await handle_redis_slowlog(
        count=args.get("count", 10),
        database=args.get("database", "main"),
    )


_TOOL_HANDLERS = {
    # Data Access
    "redis_get": _wrap_data_get,
    "redis_set": _wrap_data_set,
    "redis_delete": _wrap_data_delete,
    "redis_hget": _wrap_data_hget,
    "redis_hgetall": _wrap_data_hgetall,
    "redis_hset": _wrap_data_hset,
    "redis_lrange": _wrap_data_lrange,
    "redis_lpush": _wrap_data_lpush,
    "redis_rpush": _wrap_data_rpush,
    "redis_zrange": _wrap_data_zrange,
    "redis_xrange": _wrap_data_xrange,
    "redis_xadd": _wrap_data_xadd,
    "redis_scan_keys": _wrap_data_scan_keys,
    "redis_type": _wrap_data_type,
    "redis_ttl": _wrap_data_ttl,
    # Vector Search
    "redis_vector_create_index": _wrap_vector_create_index,
    "redis_vector_search": _wrap_vector_search,
    "redis_hybrid_search": _wrap_hybrid_search,
    "redis_vector_index_info": _wrap_vector_index_info,
    # Ops Intelligence
    "redis_server_info": _wrap_ops_server_info,
    "redis_dbsize": _wrap_ops_dbsize,
    "redis_memory_stats": _wrap_ops_memory_stats,
    "redis_stream_health": _wrap_ops_stream_health,
    "redis_client_list": _wrap_ops_client_list,
    "redis_slowlog": _wrap_ops_slowlog,
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _registry_without_sign_in(user: dict) -> bool:
    """The registry's service key while sign-in is off: there every caller is the administrator (#22474).

    For the listing only. With sign-in on the key lists what a chat may use, and it never runs a tool.
    """
    return user.get("service") is True and not get_auth_middleware().enable_auth


def _is_admin(user: dict) -> bool:
    """Admin reach needs the one admin predicate (#16333) on a verified identity (#18122).

    A verified sign-in (``VERIFIED_AUTH_METHODS``) or the auth-disabled admin. A run token, a device token or a
    dict that does not say how it authenticated gets the user limits, whatever its role.
    """
    verified = user.get("auth_method") in VERIFIED_AUTH_METHODS or user.get("auth_disabled") is True
    return verified and is_admin_role(user.get("role"))


def _awaits_a_person(tool_name: str, user: dict) -> bool:
    """Whether an admin's run may name any key in this call, because only a person's grant lets it run (#23347)."""
    return (
        tool_name in GRANT_REQUIRED_TOOLS and user.get("auth_method") == "run_jwt" and is_admin_role(user.get("role"))
    )


def _validate_write_keys(tool_name: str, args: dict, user: dict, is_admin: bool, access: ToolAccess) -> dict:
    """403 a write outside the caller's namespace; return the arguments the read check still has to judge.

    For a call that :func:`_awaits_a_person` the named keys are left to the person who approves it: the grant
    check after this one refuses the call without their grant. The database is judged either way.
    """
    keys = _extract_keys(args)  # first: a malformed key is a 400 for every caller
    if _awaits_a_person(tool_name, user):
        return {name: value for name, value in args.items() if name not in ("key", "keys")}
    if access in (ToolAccess.SCOPED_WRITE, ToolAccess.FULL_WRITE):
        for key in keys:  # ALL keys (#2511)
            valid, ns_error = validate_key_namespace(key, is_admin, access)
            if not valid:
                raise HTTPException(status_code=403, detail=ns_error)
    return args


async def _enforce_read_scope(
    tool_name: str, args: dict, current_user: dict, is_admin: bool, access: ToolAccess
) -> None:
    """403 a non-admin raw read outside the agent namespace; audit an admin read of a user-content database."""
    # A scan with no pattern reads every key, so it is judged as the "*" its handler would use (#18122).
    ok, error = validate_read_scope({"pattern": "*", **args} if tool_name == "redis_scan_keys" else args, is_admin)
    if not ok:
        raise HTTPException(status_code=403, detail=error)
    sensitive = is_restricted_database(args.get("database")) or not is_agent_index(args)
    if not (is_admin and access == ToolAccess.READ and sensitive):
        return
    from knowledge.root_read import audit_admin_read, audit_unavailable  # noqa: PLC0415

    user_id = str(current_user.get("user_id") or current_user.get("username") or "unknown")
    details = {
        "surface": "redis_mcp",
        "tool": tool_name,
        "database": args.get("database"),
        "keys": read_keys(args),
        "index": args.get(INDEX_ARG),
    }
    if not await audit_admin_read(user_id, details):
        raise audit_unavailable()


def _extract_keys(args: dict) -> list[str]:
    """Every key the call names, for namespace validation: the union of ``key`` and ``keys`` (#23347).

    A handler may read either field, so the validator reads both. A value that is not a string (``key``) or
    a list of strings (``keys``) is a 400, never coerced.
    """
    names: list[str] = []
    if args.get("key") is not None:
        if not isinstance(args["key"], str):
            raise HTTPException(status_code=400, detail="'key' must be a string")
        names.append(args["key"])
    if args.get("keys") is not None:
        keys = args["keys"]
        if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
            raise HTTPException(status_code=400, detail="'keys' must be a list of strings")
        names.extend(keys)
    return names
