# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the playbooks' service token may do in the SLM (#20248).

:data:`PLAYBOOK_ROUTES` is the whole grant: one method and one path each. ``get_current_user`` asks
here first, so on any other route the token meets the ordinary session check and is refused by it.
The websocket endpoints do not ask, so they refuse it too. Adding a route is a change to this table.

A presented token writes one audit row naming the service and the client's address, before any
permission gate has run, so it is not yet a success. The response's status is added to that row when
it is known (``middleware/playbook_audit_result.py``). A genuine token presented on a route outside
the table is recorded too. A request that cannot be recorded does not proceed, as for API keys (#16294).
"""

import re
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import update

from autobot_shared.logging_manager import get_logger
from autobot_shared.proxy_utils import get_client_ip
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
    ("POST", "/api/code-source/notify"),
    ("POST", "/api/security/certificates/report"),
)

_PATTERNS = tuple((method, re.compile(re.sub(r"\{\w+\}", "[^/]+", path))) for method, path in PLAYBOOK_ROUTES)

AUDIT_UNAVAILABLE_DETAIL = "Service requests are refused while the audit log is unavailable"


def route_accepts(method: str, path: str) -> bool:
    """Whether the token is accepted for *method* on *path*."""
    return any(method == allowed and pattern.fullmatch(path) for allowed, pattern in _PATTERNS)


async def _audit(request: Any, claims: dict, action: str, description: str) -> str:
    """Write one row for a presented token, not marked a success; return its ``log_id``."""
    from api.security import create_audit_log  # noqa: PLC0415 -- api imports services.auth
    from config import settings  # noqa: PLC0415
    from services.database import db_service  # noqa: PLC0415

    try:
        async with db_service.session() as db:
            row = await create_audit_log(
                db,
                category="authorization",
                action=action,
                username=SUBJECT,
                ip_address=get_client_ip(request, trusted_proxies=settings.trusted_proxies),
                resource_type="service",
                resource_id=SERVICE_NAME,
                description=description,
                request_method=request.method,
                request_path=request.scope["path"],
                success=False,
                extra_data={"auth_method": "playbook_token", "jti": claims.get("jti")},
            )
            return row.log_id
    except Exception as exc:
        logger.error("playbook token: audit write failed (%s)", describe_failure(exc))
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, AUDIT_UNAVAILABLE_DETAIL) from exc


async def record_playbook_result(log_id: str, response_status: int) -> None:
    """Add the response's status to the row of an accepted token; the row stays as it was if this fails."""
    from models.database import SlmNodeAuditLog  # noqa: PLC0415
    from services.database import db_service  # noqa: PLC0415

    outcome = {"response_status": response_status, "success": response_status < status.HTTP_400_BAD_REQUEST}
    try:
        async with db_service.session() as db:
            await db.execute(update(SlmNodeAuditLog).where(SlmNodeAuditLog.log_id == log_id).values(**outcome))
    except Exception as exc:
        logger.error("playbook token: audit result not recorded (%s)", describe_failure(exc))


async def _refused(request: Any, claims: dict) -> None:
    """A genuine token on a route outside the table: say so, once per request."""
    logger.warning("playbook token refused: %s is not a playbook route", request.scope.get("path"))
    if getattr(request.state, "playbook_refused", None):
        return
    request.state.playbook_refused = True
    await _audit(request, claims, "playbook_token_refused_off_allow_list", "Not a playbook route: token not accepted")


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
        await _refused(request, claims)
        return None
    known = getattr(request.state, "playbook_principal", None)
    if known is None:
        request.state.playbook_audit_id = await _audit(
            request, claims, "playbook_token_presented", "Service token of the SLM's playbooks (not a person)"
        )
        known = {"sub": SUBJECT, "username": SUBJECT, "service": True, "admin": False, "role": "operator"}
        request.state.playbook_principal = known
    return known
