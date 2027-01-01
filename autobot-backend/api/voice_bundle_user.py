# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""User endpoints for per-user voice bundle assignment (GH#8605).

Endpoints:
    GET  /api/voice/bundles                     — list available bundles (with descriptions)
    GET  /api/voice/users/{userId}/bundle       — get user's bundle assignment (self or admin)
    PUT  /api/voice/users/{userId}/bundle       — assign bundle to user (admin only, GH#8969)
"""

from typing import Optional

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from api.voice_bundle_assignment import read_assignment, write_assignment
from api.voice_bundle_constants import (
    BUNDLE_DEFINITIONS,
    VALID_BUNDLES,
    BundleAssignRequest,
)
from api.voice_bundle_helpers import _count_tools_for_bundle, voice_bundle_user_id
from auth_middleware import check_admin_permission, get_current_user
from autobot_shared.auth.permissions import is_admin_role
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from services.audit.audit import AuditCategory, AuditEvent, emit
from utils.catalog_http_exceptions import raise_auth_error

logger = get_logger(__name__)

router = APIRouter(tags=["voice", "rbac"])


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class BundleInfo(BaseModel):
    """Information about an available voice bundle."""

    name: str
    label: str
    description: str
    tool_count: int


class UserBundleResponse(BaseModel):
    """User's voice bundle assignment."""

    user_id: str
    bundle_name: Optional[str] = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _is_admin(user: dict) -> bool:
    """#12717: superadmin counts as admin here, matching this router's own writes.

    Before this, a superadmin could ASSIGN a bundle via
    PUT /voice/users/{id}/bundle — guarded by
    the admin gate below — but could not READ it back via
    the GET, because the read path came through here and only accepted "admin".
    Same superadmin-lockout class as #12704; this helper fell outside that
    issue's scope because it is not one of the six forked _require_admin deps.
    """
    return is_admin_role(user.get("role"))


def _get_user_id(user: dict) -> str:
    """Extract user_id from auth payload."""
    return voice_bundle_user_id(user) or "unknown"


def _check_self_or_admin(request: Request, current_user: dict, target_user_id: str) -> bool:
    """Verify user can access target_user_id (self or admin)."""
    current_user_id = _get_user_id(current_user)
    return current_user_id == target_user_id or _is_admin(current_user)


# ---------------------------------------------------------------------------
# GET /voice/bundles — list available bundles
# ---------------------------------------------------------------------------


@router.get("/bundles", response_model=list[BundleInfo])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="voice_list_bundles",
    error_code_prefix="VOICE",
)
async def list_voice_bundles(
    current_user: dict = Depends(get_current_user),
) -> list[BundleInfo]:
    """Return list of available voice bundles with descriptions and tool counts.

    Filters bundles based on user role (admins see all, users see allowed).
    Results are sorted by bundle name for deterministic ordering.
    """
    is_admin = _is_admin(current_user)

    result = []
    for bundle_name in sorted(VALID_BUNDLES):
        defn = BUNDLE_DEFINITIONS.get(bundle_name, {})
        try:
            tool_count = await _count_tools_for_bundle(bundle_name, is_admin=is_admin)
        except Exception as exc:
            logger.warning("Failed to count tools for bundle %s: %s", bundle_name, exc)
            tool_count = 0
        result.append(
            BundleInfo(
                name=bundle_name,
                label=defn.get("label", bundle_name),
                description=defn.get("description", ""),
                tool_count=tool_count,
            )
        )

    return result


# ---------------------------------------------------------------------------
# GET /voice/users/{userId}/bundle — get user's bundle assignment
# ---------------------------------------------------------------------------


@router.get("/users/{user_id}/bundle", response_model=UserBundleResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="voice_get_user_bundle",
    error_code_prefix="VOICE",
)
async def get_user_bundle(
    user_id: str,
    request: Request,
    current_user: dict = Depends(get_current_user),
) -> UserBundleResponse:
    """Return the explicit bundle assignment for a user.

    Permission: self or admin only.
    """
    if not _check_self_or_admin(request, current_user, user_id):
        raise_auth_error("AUTH_0003", "Cannot access other user's bundle assignment")

    return UserBundleResponse(user_id=user_id, bundle_name=await read_assignment(user_id))


# ---------------------------------------------------------------------------
# PUT /voice/users/{userId}/bundle — assign bundle to user (admin only)
# ---------------------------------------------------------------------------


def _audit_bundle_change(actor_id: str, user_id: str, outcome: str, metadata: dict) -> None:
    """One audit row for a bundle change; a failed emit is logged, never raised (``set_user_bundle``)."""
    try:
        emit(
            AuditEvent(
                category=AuditCategory.SECURITY,
                action="voice_bundle_assignment_changed",
                actor_id=actor_id,
                resource_type="user_voice_bundle",
                resource_id=user_id,
                outcome=outcome,
                metadata=metadata,
            )
        )
    except Exception:
        logger.warning("set_user_bundle: failed to emit %s audit", outcome, exc_info=True)


@router.put("/users/{user_id}/bundle", response_model=UserBundleResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="voice_set_user_bundle",
    error_code_prefix="VOICE",
)
async def set_user_bundle(
    user_id: str,
    body: BundleAssignRequest,
    request: Request,
    admin_user: dict = Depends(get_current_user),
    _admin: bool = Depends(check_admin_permission),
) -> UserBundleResponse:
    """Assign or clear a voice bundle override for a user.

    Admin-only. Bundle assignment changes a user's privilege level, so
    self-service is explicitly prohibited to prevent privilege escalation
    (GH#8969).
    """
    current_user_id = str(_get_user_id(admin_user))
    _audit_meta = {
        "target_user_id": user_id,
        "requested_bundle_name": body.bundle_name,
        "assignment_action": "clear" if body.bundle_name is None else "assign",
    }

    def _audit_failure(exc: Exception) -> None:
        _audit_bundle_change(current_user_id, user_id, "failure", {**_audit_meta, "error": str(exc)})

    stored_bundle_name = await write_assignment(user_id, body.bundle_name, current_user_id, _audit_failure)

    _audit_bundle_change(current_user_id, user_id, "success", {**_audit_meta, "bundle_name": stored_bundle_name})

    logger.info(
        "voice_bundle user_id=%s target=%s bundle=%s",
        current_user_id,
        user_id,
        stored_bundle_name,
    )

    return UserBundleResponse(user_id=user_id, bundle_name=stored_bundle_name)
