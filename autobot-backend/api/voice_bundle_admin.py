# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Admin + user endpoints for per-user voice bundle assignment (GH#8605).

Endpoints:
    GET  /api/voice/realtime/bundle/me          — resolved bundle for caller
    GET  /api/admin/voice/bundle/{user_id}      — admin: get user's assignment
    PUT  /api/admin/voice/bundle/{user_id}      — admin: set/clear user's assignment
"""

from typing import Optional

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from api.voice_bundle_assignment import read_assignment, write_assignment
from api.voice_bundle_constants import BundleAssignRequest
from api.voice_bundle_helpers import voice_bundle_user_id
from auth_middleware import check_admin_permission, get_current_user
from autobot_shared.auth.permissions import Role, is_admin_role
from autobot_shared.logging_manager import get_logger
from services.audit.audit import ComplianceEventType, emit_compliance

logger = get_logger(__name__)

# Router for authenticated users
bundle_me_router = APIRouter(tags=["voice", "rbac"])

# Router for admin operations
bundle_admin_router = APIRouter(prefix="/admin", tags=["admin", "voice", "rbac"])

# Combined router (GH#8605). NOT mounted: core_routers.py mounts bundle_me_router and
# bundle_admin_router directly (#17325); mounting this too would register every route twice.
router = APIRouter()
router.include_router(bundle_me_router, prefix="/voice")
router.include_router(bundle_admin_router)


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class BundleMeResponse(BaseModel):
    bundle_name: str
    tool_count: int
    resolution: str  # 'user_override' | 'role_default' | 'global_env'


class BundleAssignmentResponse(BaseModel):
    user_id: str
    bundle_name: Optional[str]


# ---------------------------------------------------------------------------
# GET /voice/realtime/bundle/me
# ---------------------------------------------------------------------------


@bundle_me_router.get("/realtime/bundle/me", response_model=BundleMeResponse)
async def get_my_bundle(
    request: Request,
    current_user: dict = Depends(get_current_user),
) -> BundleMeResponse:
    """Return the resolved voice bundle for the authenticated caller."""
    from api.redis_mcp.rbac import resolve_bundle_for_user  # noqa: PLC0415
    from api.voice_bundle_user import _count_tools_for_bundle  # noqa: PLC0415

    user_id = voice_bundle_user_id(current_user)
    role = current_user.get("role", Role.USER.value)
    is_admin = is_admin_role(role)  # #12717: superadmin must not see a reduced tool count

    bundle_name, resolution = await resolve_bundle_for_user(str(user_id), role=role)
    tool_count = await _count_tools_for_bundle(bundle_name, is_admin=is_admin)

    return BundleMeResponse(
        bundle_name=bundle_name,
        tool_count=tool_count,
        resolution=resolution,
    )


# ---------------------------------------------------------------------------
# GET /admin/voice/bundle/{user_id}
# ---------------------------------------------------------------------------


@bundle_admin_router.get("/voice/bundle/{user_id}", response_model=BundleAssignmentResponse)
async def get_user_bundle(
    user_id: str,
    request: Request,
    _admin: bool = Depends(check_admin_permission),
) -> BundleAssignmentResponse:
    """Return the explicit bundle assignment for a user (admin only)."""
    return BundleAssignmentResponse(user_id=user_id, bundle_name=await read_assignment(user_id))


# ---------------------------------------------------------------------------
# PUT /admin/voice/bundle/{user_id}
# ---------------------------------------------------------------------------


@bundle_admin_router.put("/voice/bundle/{user_id}", response_model=BundleAssignmentResponse)
async def set_user_bundle(
    user_id: str,
    body: BundleAssignRequest,
    request: Request,
    admin_user: dict = Depends(get_current_user),
    _admin: bool = Depends(check_admin_permission),
) -> BundleAssignmentResponse:
    """Assign or clear a voice bundle override for a user (admin only)."""
    admin_id = voice_bundle_user_id(admin_user) or "unknown"
    stored_bundle_name = await write_assignment(user_id, body.bundle_name, str(admin_id))

    # Audit log
    emit_compliance(
        ComplianceEventType.CONFIG_CHANGED,
        str(admin_id),
        resource_type="user_voice_bundle",
        resource_id=user_id,
        metadata={
            "target_user_id": user_id,
            "bundle_name": body.bundle_name,
            "action": "clear" if body.bundle_name is None else "assign",
        },
    )

    logger.info(
        "voice_bundle admin_id=%s target=%s bundle=%s",
        admin_id,
        user_id,
        body.bundle_name,
    )

    return BundleAssignmentResponse(user_id=user_id, bundle_name=stored_bundle_name)
