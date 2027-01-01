# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the playbooks' service token may do in the SLM (#20248).

:data:`PLAYBOOK_ROUTES` is the whole grant: one method and one path each. ``get_current_user`` asks
here first, so on any other route the token meets the ordinary session check and is refused by it.
The websocket endpoints do not ask, so they refuse it too. Adding a route is a change to this table.

Every accepted request writes one audit row naming the service. A request that cannot be recorded
does not proceed, as for API keys (#16294).
"""

import re
from typing import Any

from fastapi import HTTPException, status

from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from autobot_shared.slm_playbook_token import SERVICE_NAME, SUBJECT, verified_claims

logger = get_logger(__name__)

#: Every request the playbooks make with the token. ``{...}`` stands for one path segment.
PLAYBOOK_ROUTES: tuple[tuple[str, str], ...] = (
    ("GET", "/api/health/playbook-token"),
    ("POST", "/api/nodes"),
    ("GET", "/api/nodes/{node_id}/vnc-credentials"),
    ("POST", "/api/nodes/{node_id}/vnc-credentials"),
    ("GET", "/api/nodes/{node_id}/rdp-credentials"),
    ("POST", "/api/nodes/{node_id}/rdp-credentials"),
    ("POST", "/api/code-sync/nodes/{node_id}/mark-synced"),
    ("GET", "/api/code-source/node-code-versions"),
    ("POST", "/api/security/certificates/report"),
)

_PATTERNS = tuple((method, re.compile(re.sub(r"\{\w+\}", "[^/]+", path))) for method, path in PLAYBOOK_ROUTES)

AUDIT_UNAVAILABLE_DETAIL = "Service requests are refused while the audit log is unavailable"


def route_accepts(method: str, path: str) -> bool:
    """Whether the token is accepted for *method* on *path*."""
    return any(method == allowed and pattern.fullmatch(path) for allowed, pattern in _PATTERNS)


async def _audit(request: Any, claims: dict) -> None:
    from api.security import create_audit_log  # noqa: PLC0415 -- api imports services.auth
    from services.database import db_service  # noqa: PLC0415

    try:
        async with db_service.session() as db:
            await create_audit_log(
                db,
                category="authorization",
                action="playbook_token_request",
                username=SUBJECT,
                resource_type="service",
                resource_id=SERVICE_NAME,
                description="Request by the SLM's playbooks (a service, not a person)",
                request_method=request.method,
                request_path=request.scope["path"],
                extra_data={"auth_method": "playbook_token", "jti": claims.get("jti")},
            )
    except Exception as exc:
        logger.error("playbook token: audit write failed (%s)", describe_failure(exc))
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, AUDIT_UNAVAILABLE_DETAIL) from exc


async def playbook_principal(request: Any, token: str, slm_secret: str) -> dict | None:
    """The service caller behind *token* on a route that accepts it, else ``None``.

    ``role`` lets the route's own permission gate pass; the table above is what limits the caller.
    Remembered on the request, so a router gate and a route dependency record it once.
    """
    if request is None:
        return None
    claims = verified_claims(token, slm_secret)
    if claims is None:
        return None
    if not route_accepts(request.method, request.scope.get("path", "")):
        logger.warning("playbook token refused: %s is not a playbook route", request.scope.get("path"))
        return None
    known = getattr(request.state, "playbook_principal", None)
    if known is None:
        await _audit(request, claims)
        known = {"sub": SUBJECT, "username": SUBJECT, "service": True, "admin": False, "role": "operator"}
        request.state.playbook_principal = known
    return known
