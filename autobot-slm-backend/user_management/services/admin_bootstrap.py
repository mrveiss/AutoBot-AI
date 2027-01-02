# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The ONE way the SLM creates its initial admin user (#1900, #18395, #22420).

SLM startup (``main.py:_ensure_admin_user``) and the RBAC setup playbook (``setup-rbac.yml``) both call
``create_admin_user``, so the reserved-name and email rules, the audit entry and the admin role assignment
are the shared ``UserService.create_user``'s and are written once. The password arrives in plain text and is
hashed by ``create_user``; it is never logged.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_slm_admin import slm_admin_username
from autobot_shared.user_management.user_service_errors import DuplicateUserError
from user_management.models.role import Role
from user_management.services.base_service import TenantContext
from user_management.services.user_service import UserService

if TYPE_CHECKING:
    from user_management.models.user import User

logger = get_logger(__name__)

ADMIN_EMAIL = "admin@slm.local"
_ADMIN_ROLE_NAME = "admin"


async def admin_role_ids(session: AsyncSession) -> list[uuid.UUID]:
    """The seeded system 'admin' role's id as a list, or empty when the roles are not seeded yet.

    ``Role.name`` is unique only within a company, not among system roles, so a duplicate must not raise.
    """
    result = await session.execute(select(Role.id).where(Role.name == _ADMIN_ROLE_NAME, Role.is_system.is_(True)))
    role_id = result.scalars().first()
    return [role_id] if role_id is not None else []


async def find_startup_admin(session: AsyncSession, username: str) -> tuple[User | None, bool]:
    """The admin named *username*, and whether the name is ambiguous: accounts that differ only in case (#22504).

    An ambiguous name is logged and startup goes on. The caller then neither syncs a password nor creates an
    admin; a person decides which account stays.
    """
    service = UserService(session, TenantContext(is_platform_admin=True))
    try:
        return await service.get_user_by_username(username), False
    except DuplicateUserError:
        logger.error("Several accounts match the SLM admin name %r by case and none exactly: none was used", username)
        return None, True


async def create_admin_user(
    session: AsyncSession, password: str, username: str | None = None, email: str = ADMIN_EMAIL
) -> bool:
    """Create the platform admin through ``UserService.create_user``, holding the admin role when it is seeded.

    Returns False when the user already exists (a race or a repeat run). A reserved username raises
    ``ReservedUsernameError`` from ``create_user`` for the caller to report. The row is committed here: the
    playbook's plain ``async with`` session never commits, and a commit inside ``async_session_scope`` (SLM
    startup) is harmless because its exit commit then has nothing left to write.
    """
    username = username or slm_admin_username()
    role_ids = await admin_role_ids(session)
    if not role_ids:
        logger.warning("The system 'admin' role is not seeded: creating the admin without a role")
    service = UserService(session, TenantContext(is_platform_admin=True))
    try:
        await service.create_user(
            email=email,
            username=username,
            password=password,
            display_name="SLM Admin",
            is_platform_admin=True,
            role_ids=role_ids,
        )
    except DuplicateUserError:
        return False
    await session.commit()
    return True
