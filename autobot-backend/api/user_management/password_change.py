# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Password Change API Endpoint

REST API for changing a user's password.

Split out of ``users.py`` (#15743): the account-takeover fix here needed a
caller-identity gate of its own, and ``users.py`` was already at the
repo's file-size ceiling (``scripts/check_python_file_size.py``), so this
stays a sibling router (mirrors ``organizations.py`` / ``teams.py``)
rather than growing that file past it.
"""

import uuid

from fastapi import APIRouter, Depends

from api.schemas_agent import PasswordChangedResponse
from api.user_management.dependencies import (
    get_current_user,
    get_tenant_context,
    get_user_service,
    require_self_or_admin,
    user_management_route_marker,
)
from autobot_shared.logging_manager import get_logger
from user_management.middleware.rate_limit import TargetedPasswordChangeRateLimiter
from user_management.password_change import apply_password_change
from user_management.schemas import PasswordChange
from user_management.services import TenantContext, UserService

router = APIRouter(prefix="/users", tags=["Users"])
logger = get_logger(__name__)


async def authorize_password_change(
    user_id: uuid.UUID,
    context: TenantContext = Depends(get_tenant_context),
) -> bool:
    """Gate change-password by the caller's identity, never the request body.

    Returns the value of ``require_current`` the service must be called with.

    Issue #15743: the request used to control ``require_current`` directly
    (omit ``current_password`` and verification switched itself off), and
    nothing compared the caller to the path's ``user_id`` at all.

    Self-service (caller == target) always re-verifies the current
    password -- an admin changing their OWN password gets no shortcut. Any
    other target requires an actual platform-admin check, the same
    ``require_platform_admin`` gate ``set_user_role`` uses rather than a
    second admin mechanism, and only then skips verification (the
    admin-reset path). Never the other way around.

    Declared as a route DEPENDENCY, not called from inside the handler, and
    that is deliberate (#15737). A gate invoked in a function body is
    invisible to anything reading the route: it does not appear in the
    ``Dependant`` tree, so
    ``api/user_management/user_management_route_posture_test.py`` would keep
    reporting this route as plain "authenticated" after the hole was closed,
    and a future reader would trace the same four layers #15737 documents
    and reach the same wrong conclusion. Being a dependency is what makes
    the gate legible and what makes the posture suite able to see it.

    The decision itself is ``dependencies.require_self_or_admin`` (#15738),
    which is shared with reading and updating a user.
    """
    return await require_self_or_admin(user_id, context)


@router.post(
    "/{user_id}/change-password",
    response_model=PasswordChangedResponse,
    summary="Change password",
    description="Change a user's password.",
    dependencies=[Depends(user_management_route_marker)],
)
async def change_password(
    user_id: uuid.UUID,
    password_data: PasswordChange,
    user_service: UserService = Depends(get_user_service),
    current_user: dict = Depends(get_current_user),
    context: TenantContext = Depends(get_tenant_context),
    require_current: bool = Depends(authorize_password_change),
):
    """Change a password: self-service with the current one, or an actual
    platform admin resetting another user's without it (#15743)."""
    await apply_password_change(
        user_service,
        TargetedPasswordChangeRateLimiter(),
        user_id=user_id,
        actor_id=context.user_id,
        current_password=password_data.current_password,
        new_password=password_data.new_password,
        require_current=require_current,
        current_token=current_user.get("token"),  # this session is preserved in the session store
    )
    return PasswordChangedResponse(message="Password changed successfully")
