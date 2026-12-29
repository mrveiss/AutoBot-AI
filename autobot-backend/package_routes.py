# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one dispatcher behind ``/api/packages/{name}/{path}`` (#18015).

A package registers no router: it fills routes of its manifest and the base serves them here. The caller is
signed in by the base, then the route's ``access`` is applied; the package sees neither. The path is outside the
OpenAPI schema, which does not change with what is installed.
"""

from __future__ import annotations

import asyncio
import json
from types import MappingProxyType
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from auth_middleware import check_admin_permission, get_current_user
from auth_rbac import require_permission
from autobot_shared.auth.permissions import Permission
from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.plugin_sdk.base import PluginRegistry
from autobot_shared.plugin_sdk.hooks import is_package_running, refresh_plugin_activity
from autobot_shared.plugin_sdk.loader import PluginLoader
from autobot_shared.plugin_sdk.route_contract import ADMIN_ACCESS, USER_ACCESS, PackageRequest
from autobot_shared.plugin_sdk.route_registry import (
    RegisteredRoute,
    RouteBusy,
    RouteGone,
    RouteRegistry,
    RouteTimeout,
)
from autobot_shared.rate_limiter import RateLimiter
from autobot_shared.rate_limiter_window import WindowFailurePolicy
from autobot_shared.security.failure_description import describe_failure
from plugin_enable_state import PLUGIN_ENABLE_READ_TIMEOUT_S, decide_plugin_enabled

logger = get_logger(__name__)
router = APIRouter()

RATE_PER_MINUTE = env_int_clamped("AUTOBOT_PACKAGE_ROUTE_RATE_PER_MINUTE", 120, min_v=1, max_v=10000)
_RATE_WINDOW_S = 60
_limiter = RateLimiter("package-route", window_failure_policy=WindowFailurePolicy.LOCAL, log_label="package routes")
_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]
_BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})
_ENCODED_SEPARATORS = ("%2f", "%5c")
_NOW_DISABLED = ". It is now disabled and must be enabled before it can be loaded again"
_NOT_RECORDED = ". It could not be confirmed as disabled; other workers may still serve it"


def _refusal(code: int, detail: str, **headers: str) -> HTTPException:
    """A fixed text: an answer says nothing about the package or the route."""
    return HTTPException(status_code=code, detail=detail, headers=headers or None)


def _missing() -> HTTPException:
    return _refusal(status.HTTP_404_NOT_FOUND, "Not found")


def _segments(request: Request, path: str) -> list[str]:
    """The path's segments; 404 for an empty, dot or backslash segment and for an encoded separator."""
    raw = request.scope.get("raw_path", b"").decode("latin-1").lower()
    segments = path.split("/")
    unsafe = any(s in ("", ".", "..") or "\\" in s for s in segments)
    if unsafe or any(code in raw or code in path.lower() for code in _ENCODED_SEPARATORS):
        raise _missing()
    return segments


async def _admit(request: Request, user: dict, access: str) -> None:
    """403 unless *user* has what the route's ``access`` asks."""
    refused = _refusal(status.HTTP_403_FORBIDDEN, "Not permitted")
    try:
        if access == ADMIN_ACCESS:
            await check_admin_permission(request)
        elif access != USER_ACCESS:
            await require_permission(Permission(access))(request, user)
        elif not user.get("role"):
            raise refused
    except HTTPException as exc:
        if exc.status_code != status.HTTP_403_FORBIDDEN:
            raise
        raise refused from None


async def _request_of(request: Request, parameters: dict, user: dict) -> PackageRequest:
    """What the handler is given: no header, cookie or token."""
    body: Any = None
    if request.method in _BODY_METHODS and (raw := await request.body()):
        try:
            body = json.loads(raw)
        except (ValueError, RecursionError):
            raise _refusal(status.HTTP_400_BAD_REQUEST, "The body is not JSON") from None
    return PackageRequest(
        method=request.method,
        path_params=MappingProxyType(parameters),
        query=MappingProxyType(dict(request.query_params)),
        body=body,
        user_id=str(user.get("user_id") or user.get("username") or ""),
        role=str(user.get("role") or ""),
    )


def _failed(name: str, error: BaseException) -> HTTPException:
    logger.error("Package %s: a route failed: %s", name, describe_failure(error))
    return _refusal(status.HTTP_500_INTERNAL_SERVER_ERROR, "The package route failed")


async def _answer(name: str, entry: RegisteredRoute, given: PackageRequest) -> Response:
    """The handler's JSON data, run as its package; every other outcome is a fixed answer."""
    try:
        ok, result = await RouteRegistry().call(name, entry, given)
    except RouteBusy:
        raise _refusal(status.HTTP_503_SERVICE_UNAVAILABLE, "Busy, try again", **{"Retry-After": "1"}) from None
    except RouteTimeout:
        logger.error("Package %s: a route did not answer in time", name)
        raise _refusal(status.HTTP_504_GATEWAY_TIMEOUT, "The package route timed out") from None
    except RouteGone:
        raise _missing() from None
    if not ok:
        raise _failed(name, result)
    try:
        content = json.dumps(result, allow_nan=False)
    except Exception as error:  # noqa: BLE001 -- whatever a package's value raises is its failure, and is logged
        raise _failed(name, error) from None
    return Response(content=content, media_type="application/json")


@router.api_route("/packages/{name}/{path:path}", methods=_METHODS, include_in_schema=False)
async def serve_package_route(
    name: str, path: str, request: Request, user: dict = Depends(get_current_user)
) -> Response:
    """Serve one declared route of a running package; anything else is 404, after sign-in."""
    caller = str(user.get("user_id") or user.get("username") or "")
    if not await _limiter.acquire_window(caller, max_requests=RATE_PER_MINUTE, window_seconds=_RATE_WINDOW_S):
        raise _refusal(status.HTTP_429_TOO_MANY_REQUESTS, "Too many requests", **{"Retry-After": str(_RATE_WINDOW_S)})
    segments = _segments(request, path)
    await refresh_plugin_activity()  # a disable on any worker reaches this one
    found = RouteRegistry().find(name, request.method, segments) if is_package_running(name) else None
    if found is None:
        raise _missing()
    entry, parameters = found
    await _admit(request, user, entry.route.access)
    return await _answer(name, entry, await _request_of(request, parameters, user))


async def disable_before_unload(name: str, user: dict, loader: PluginLoader) -> str:
    """Before the unload of a package with routes: end its requests, then record it as disabled.

    Returns the answer's note on that, else "". Unload acts in one worker; the recorded decision reaches the
    others. New requests are refused from the start, and the running ones end before the package is disabled.
    """
    plugin = PluginRegistry().get_plugin(name)
    if plugin is None or not plugin.manifest.routes:
        return ""
    try:
        await RouteRegistry().drain(name)
        return await _record_disabled(name, user, loader)
    except BaseException:  # the unload will not follow, so the package must not go on refusing
        RouteRegistry().reopen(name)
        raise


async def _record_disabled(name: str, user: dict, loader: PluginLoader) -> str:
    """Record the disable, given no longer than the enable table gets; a failure does not stop the unload."""
    try:
        await asyncio.wait_for(decide_plugin_enabled(name, False, user, loader), PLUGIN_ENABLE_READ_TIMEOUT_S)
    except Exception as error:  # noqa: BLE001 -- a timeout too: the unload goes on, as past every failing store
        logger.error("Package %s: the disable could not be confirmed: %s", name, describe_failure(error))
        return _NOT_RECORDED
    return _NOW_DISABLED
