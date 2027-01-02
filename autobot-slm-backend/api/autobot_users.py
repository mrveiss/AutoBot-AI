# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
AutoBot Application User Management API

Manages users in the remote AutoBot database (AUTOBOT_POSTGRES_HOST:5432/autobot_users).
These are application users who access AutoBot features (chat, workflows, etc.).
"""

import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.auth.permissions import Permission
from autobot_shared.http_refusal import duplicate_user_conflict, fixed_refusal
from autobot_shared.user_management import last_platform_admin
from autobot_shared.user_management.revocation_outcome import (
    RENAME_REVOCATION_INCOMPLETE_MESSAGE,
    commit_or_503,
    reset_password_or_refuse,
)
from autobot_shared.user_management.user_service_errors import DuplicateUserError, UserNotFoundError
from services.auth import require_permission
from user_management.database import get_autobot_db, reraise_database_fault
from user_management.schemas.user import (
    PasswordChange,
    UserCreate,
    UserListResponse,
    UserResponse,
    UserUpdate,
)
from user_management.services import TenantContext
from user_management.services.autobot_database_user_service import AutobotDatabaseUserService

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/autobot-users", tags=["autobot-users"])


class AutobotUserListResponse(UserListResponse):
    """A page of AutoBot users, and how many stored on that page could not be read."""

    unreadable: int = 0


def _readable_users(users: list) -> list[UserResponse]:
    """The users that can be shown. One with a damaged record is left out and logged, and hides no other."""
    readable = []
    for user in users:
        try:
            readable.append(UserResponse.model_validate(user))
        except ValidationError as exc:
            fields = sorted({str(error["loc"][0]) for error in exc.errors() if error["loc"]})
            logger.error("AutoBot user %s cannot be read: %s", user.id, ", ".join(fields))
    return readable


@router.post("", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def create_autobot_user(
    user_data: UserCreate,
    current_user: dict = Depends(require_permission(Permission.ADMIN_USERS_WRITE)),
    db: AsyncSession = Depends(get_autobot_db),
) -> UserResponse:
    """Create a new AutoBot application user."""
    logger.info("Creating AutoBot user: %s", user_data.username)
    context = TenantContext(is_platform_admin=True)
    user_service = AutobotDatabaseUserService(db, context)

    try:
        created = await user_service.create_user(
            email=user_data.email,
            username=user_data.username,
            password=user_data.password,
            display_name=user_data.display_name,
            role_ids=user_data.role_ids,
        )
    except Exception as e:
        reraise_database_fault(e)
        logger.error("Failed to create AutoBot user: %s", e)
        raise fixed_refusal(status.HTTP_400_BAD_REQUEST) from e
    # The new row has no roles loaded, so it is read again.
    return UserResponse.model_validate(await user_service.get_user(created.id))


@router.get("", response_model=AutobotUserListResponse)
async def list_autobot_users(
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=1000),
    search: str = Query(None),
    current_user: dict = Depends(require_permission(Permission.ADMIN_USERS_WRITE)),
    db: AsyncSession = Depends(get_autobot_db),
) -> AutobotUserListResponse:
    """List AutoBot application users with pagination and search."""
    logger.info("Listing AutoBot users (skip=%d, limit=%d, search=%s)", skip, limit, search)
    context = TenantContext(is_platform_admin=True)
    user_service = AutobotDatabaseUserService(db, context)

    users, total = await user_service.list_users(limit=limit, offset=skip, search=search)
    readable = _readable_users(users)
    return AutobotUserListResponse(
        users=readable, total=total, limit=limit, offset=skip, unreadable=len(users) - len(readable)
    )


@router.get("/{user_id}", response_model=UserResponse)
async def get_autobot_user(
    user_id: uuid.UUID,
    current_user: dict = Depends(require_permission(Permission.ADMIN_USERS_WRITE)),
    db: AsyncSession = Depends(get_autobot_db),
) -> UserResponse:
    """Get AutoBot user by ID."""
    context = TenantContext(is_platform_admin=True)
    user_service = AutobotDatabaseUserService(db, context)

    user = await user_service.get_user(user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return UserResponse.model_validate(user)


@router.patch("/{user_id}", response_model=UserResponse)
async def update_autobot_user(
    user_id: uuid.UUID,
    updates: UserUpdate,
    current_user: dict = Depends(require_permission(Permission.ADMIN_USERS_WRITE)),
    db: AsyncSession = Depends(get_autobot_db),
) -> UserResponse:
    """Update AutoBot user."""
    logger.info("Updating AutoBot user: %s", user_id)
    context = TenantContext(is_platform_admin=True)
    user_service = AutobotDatabaseUserService(db, context)

    try:
        user = await user_service.update_user(
            user_id=user_id,
            email=updates.email,
            username=updates.username,
            display_name=updates.display_name,
            bio=updates.bio,
            avatar_url=updates.avatar_url,
            preferences=updates.preferences,
        )
        response = UserResponse.model_validate(user)
    except UserNotFoundError as e:
        logger.error("Failed to update AutoBot user: %s", e)
        raise fixed_refusal(status.HTTP_404_NOT_FOUND) from e
    except DuplicateUserError as exc:  # admin-only route: the 409 names the field, never the value
        raise duplicate_user_conflict(exc) from exc
    await commit_or_503(db, RENAME_REVOCATION_INCOMPLETE_MESSAGE)  # any other failure surfaces as a 500 (#20505)
    return response


@router.post("/{user_id}/change-password", status_code=status.HTTP_200_OK)
async def change_autobot_user_password(
    user_id: uuid.UUID,
    payload: PasswordChange,
    current_user: dict = Depends(require_permission(Permission.ADMIN_USERS_WRITE)),
    db: AsyncSession = Depends(get_autobot_db),
) -> dict:
    """Reset an AutoBot user's password (admin action — no current password required)."""
    logger.info("Admin password reset for AutoBot user: %s", user_id)
    context = TenantContext(is_platform_admin=True)
    return await reset_password_or_refuse(AutobotDatabaseUserService(db, context), db, user_id, payload)


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_autobot_user(
    user_id: uuid.UUID,
    current_user: dict = Depends(require_permission(Permission.ADMIN_USERS_WRITE)),
    db: AsyncSession = Depends(get_autobot_db),
) -> None:
    """Delete AutoBot user."""
    logger.info("Deleting AutoBot user: %s", user_id)
    context = TenantContext(is_platform_admin=True)
    user_service = AutobotDatabaseUserService(db, context)

    try:
        await user_service.delete_user(user_id)
    except last_platform_admin.LastPlatformAdminError as exc:  # #21018: before the catch-all, which answers 404
        raise await last_platform_admin.refuse_last_platform_admin(db, exc) from exc
    except Exception as e:
        reraise_database_fault(e)
        logger.error("Failed to delete AutoBot user: %s", e)
        raise fixed_refusal(status.HTTP_404_NOT_FOUND) from e

    await commit_or_503(db)  # a failed revocation is answered, not only logged (#20443)
