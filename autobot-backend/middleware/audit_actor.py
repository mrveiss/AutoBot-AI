# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who an audited request acted as, and why it failed (#22622).

Authentication is the ``get_current_user`` route dependency, so it runs *after* the audit middleware has
seen the request. The dependency records the principal it resolved with ``record_principal``; the middleware
reads it back with ``audit_actor_for`` once ``call_next`` has returned. No request header is ever consulted:
the client controls them, so an identity header is not evidence of who the caller is.
"""

import functools
from typing import Any, Awaitable, Callable, Dict, Optional

from fastapi import Request

from autobot_shared.principal import ANONYMOUS_ACTOR, resolve_audit_actor_id

_STATE_ATTR = "audit_principal"

#: Reason classes for a *returned* non-2xx response (status code -> reason).
_STATUS_REASONS = {
    400: "bad_request",
    401: "authentication_required",
    403: "forbidden",
    404: "not_found",
    409: "conflict",
    422: "validation_failed",
    429: "rate_limited",
    502: "bad_gateway",
    503: "service_unavailable",
    504: "gateway_timeout",
}


def _state(request: Any) -> Any:
    """The request's ``state``, or None for a caller with none (a bare or absent request): nothing is recorded."""
    return getattr(request, "state", None)


def record_principal(request: Request, principal: Optional[Dict[str, Any]]) -> None:
    """Remember the principal the auth layer resolved, for the audit middleware to read after the route."""
    state = _state(request)
    if principal is not None and state is not None:  # a later failed lookup must not erase an admitted principal
        setattr(state, _STATE_ATTR, principal)


def recorded_principal(request: Request) -> Optional[Dict[str, Any]]:
    """The principal recorded on *request* so far, or None."""
    return getattr(_state(request), _STATE_ATTR, None)


def restore_principal(request: Request, previous: Optional[Dict[str, Any]]) -> None:
    """Put back the principal recorded before a resolver ran, dropping the one it recorded but a later gate refused."""
    state = _state(request)
    if state is None:
        return
    if previous is None:
        if hasattr(state, _STATE_ATTR):
            delattr(state, _STATE_ATTR)
    else:
        setattr(state, _STATE_ATTR, previous)


def records_principal(dependency: Callable[[Request], Awaitable[Dict[str, Any]]]):
    """Wrap an auth dependency so the principal it resolves is recorded for the audit actor, behaviour unchanged."""

    @functools.wraps(dependency)
    async def _recording(request: Request) -> Dict[str, Any]:
        principal = await dependency(request)
        record_principal(request, principal)
        return principal

    return _recording


def records_principal_sync(resolver: Callable[..., Optional[Dict[str, Any]]]):
    """``records_principal`` for a sync ``(self, request)`` resolver, e.g. ``AuthMiddleware.get_user_from_request``."""

    @functools.wraps(resolver)
    def _recording(self, request: Request) -> Optional[Dict[str, Any]]:
        principal = resolver(self, request)
        record_principal(request, principal)
        return principal

    return _recording


def audit_actor_for(request: Request) -> str:
    """The actor id to audit: the authenticated principal's id, else ``anonymous`` (never ``system``)."""
    principal = recorded_principal(request)
    actor = resolve_audit_actor_id(principal) if isinstance(principal, dict) else None
    return actor or ANONYMOUS_ACTOR


def credential_kind(request: Request) -> str:
    """Which kind of credential the request presented. The credential itself is never read or recorded."""
    if request.headers.get("authorization"):
        return "bearer"
    return "session" if request.headers.get("x-session-id") else "none"


def error_reason(status_code: Optional[int], exc: Optional[BaseException] = None) -> Optional[str]:
    """A reason class for a failed request, or None for a success. A raised error records its class, not its text."""
    if exc is not None:
        return type(exc).__name__
    if status_code is None or status_code < 400:
        return None
    return _STATUS_REASONS.get(status_code) or ("server_error" if status_code >= 500 else "client_error")
