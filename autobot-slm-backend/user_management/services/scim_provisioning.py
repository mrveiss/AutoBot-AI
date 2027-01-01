# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""SCIM user provisioning: create the user an IdP push describes, refusals as SCIM errors (#22420)."""

from typing import Awaitable, TypeVar

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.logging_manager import get_logger
from autobot_shared.user_management.revocation_outcome import RevocationIncompleteError, commit_reporting_revocation
from autobot_shared.user_management.user_service_errors import DuplicateUserError, ReservedUsernameError
from user_management.models import User
from user_management.services.base_service import TenantContext
from user_management.services.user_service import UserService

logger = get_logger(__name__)
_T = TypeVar("_T")

SCIM_ERROR_SCHEMA = "urn:ietf:params:scim:api:messages:2.0:Error"


def scim_error(
    detail: str, scim_type: str | None = "invalidValue", status_code: int = status.HTTP_400_BAD_REQUEST
) -> dict:
    """A SCIM error body; ``scimType`` is left out for a server error, which RFC 7644 gives none."""
    error = {"schemas": [SCIM_ERROR_SCHEMA], "detail": detail, "status": str(status_code)}
    return {**error, "scimType": scim_type} if scim_type else error


async def or_conflict(operation: Awaitable[_T]) -> _T:
    """*operation*'s result; a username or email that another account also holds is a SCIM 409 (#22504)."""
    try:
        return await operation
    except DuplicateUserError as exc:
        detail = f"More than one account would match this {exc.field}"
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=scim_error(detail, "uniqueness", status.HTTP_409_CONFLICT)
        ) from exc


async def commit_new_user(db: AsyncSession) -> None:
    """Commit a create, swallowing a failed revocation marker AND a failed membership-epoch bump (#20443).

    Safe for a just-created user: a 503 would send the IdP back to a 409 on its retry, and the account has no
    sessions to revoke and no team memberships whose lookup caches could be stale, so nothing is left unprotected.
    """
    try:
        await commit_reporting_revocation(db)
    except RevocationIncompleteError:
        logger.warning(
            "Post-commit invalidation not recorded for a user created inactive; it has no sessions yet (#20443)"
        )


async def provision_user(db: AsyncSession, fields: dict) -> User:
    """Create the user a SCIM push describes; refusals become SCIM errors (#22420)."""
    user_svc = UserService(db, TenantContext(is_platform_admin=True))
    try:
        user = await user_svc.create_user(
            email=fields["email"],
            username=fields["username"],
            display_name=fields["display_name"],
        )
        if not fields["active"]:
            await user_svc.deactivate_user(user.id)
        await commit_new_user(db)
    except ReservedUsernameError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=scim_error(str(exc), "invalidValue", status.HTTP_400_BAD_REQUEST),
        ) from exc
    except DuplicateUserError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=scim_error(str(exc), "uniqueness", 409),
        ) from exc
    return user
