# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Foundation of the shared ``UserService`` (#15068).

Both backends carried their own ``user_service.py``. The copies were the same
class apart from four hunks, each of which one side had and the other lacked.
They now share one implementation, split across modules to stay under the
600-line ceiling:

- ``user_service_base`` (this module): model binding, the two per-service
  hooks, password utilities, lookups and audit logging.
- ``user_service_lifecycle``: password change, (de)activation, deletion.
- ``user_service_access``: authentication and role management.
- ``user_service``: creation, listing and profile updates, and the assembled
  ``UserService``.

The concrete ``User`` differs per backend (the backend's carries activity
relationships the SLM must not gain, #12647), so it is **injected**, as
``OrganizationService`` does: each backend subclasses ``UserService`` and binds
``user_model``. ``Role``/``UserRole``/``AuditLog`` are already one shared class.
"""

import secrets
import uuid
from typing import Any, ClassVar

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from autobot_shared.auth.jwt_core import hash_password, verify_password
from autobot_shared.logging_manager import get_logger
from autobot_shared.user_management.audit_rows import audit_row
from autobot_shared.user_management.base_service import BaseService, TenantContext
from autobot_shared.user_management.email_normalization import email_matches
from autobot_shared.user_management.models.role import UserRole
from autobot_shared.user_management.models.user import UserCore
from autobot_shared.user_management.user_service_errors import DuplicateUserError

logger = get_logger(__name__)


class UserServiceBase(BaseService):
    """Model binding, hooks and shared helpers for ``UserService``."""

    #: Concrete ``User`` mapping for this backend; a subclass of ``UserCore``.
    user_model: ClassVar[type[UserCore]]

    #: Whether the tokens of this service's users are verified against Redis even though this
    #: process routes its own password epochs elsewhere: the SLM managing the backend's database
    #: users (#20443). The marker is written where the tokens are checked, not where this process keeps its own.
    epoch_in_redis: ClassVar[bool] = False

    def __init__(self, session: AsyncSession, context: TenantContext | None = None):
        """Initialize the service, failing fast if ``user_model`` is unbound.

        Raises:
            TypeError: the subclass did not bind ``user_model``. Failing here
                beats an ``AttributeError`` inside a query that hides the cause.
        """
        if getattr(type(self), "user_model", None) is None:
            raise TypeError(
                f"{type(self).__name__} must bind 'user_model' — see "
                "autobot_shared/user_management/user_service_base.py (#15068)"
            )
        super().__init__(session, context)

    # -------------------------------------------------------------------------
    # Per-service hooks — no-ops here, supplied by a backend that has the means
    # -------------------------------------------------------------------------

    async def invalidate_other_sessions(self, user_id: uuid.UUID, current_token: str | None) -> int:
        """Revoke this user's other sessions after a password change.

        The password epoch already revokes every session in both services; this
        hook is for a service with a session store of its own (the backend's
        ``SessionService``). Returns how many sessions it invalidated.
        """
        return 0

    async def reassign_memory(self, user_id: uuid.UUID, reassign_to: uuid.UUID) -> dict[str, Any]:
        """Transfer ownership of the user's memory records before deletion.

        Only the backend owns memory records. Returns per-store counts.
        """
        return {}

    async def check_session_reassign(self, user_id: uuid.UUID) -> None:
        """Raise ``SessionReassignError`` if ``reassign_sessions`` would refuse, writing nothing (#20029)."""

    async def reassign_sessions(self, user_id: uuid.UUID) -> dict[str, Any]:
        """Hand the user's chat sessions to a successor before they are deleted or deactivated (#20029).

        Only the backend owns chat sessions. Raises ``SessionReassignError`` to refuse the removal when a
        session would be left without a receiving owner. Returns counts for the audit entry.
        """
        return {}

    # -------------------------------------------------------------------------
    # Password utilities
    # -------------------------------------------------------------------------

    @staticmethod
    def hash_password(password: str) -> str:
        """Hash a plain-text password with bcrypt."""
        return hash_password(password)

    @staticmethod
    def verify_password(password: str, password_hash: str) -> bool:
        """Return True if *password* matches the bcrypt *password_hash*."""
        return verify_password(password, password_hash)

    @staticmethod
    def generate_temp_password() -> str:
        """Generate a secure temporary password."""
        return secrets.token_urlsafe(16)

    # -------------------------------------------------------------------------
    # Lookups
    # -------------------------------------------------------------------------

    def _user_with_roles(self, include_deleted: bool = False) -> Any:
        """SELECT of non-deleted users (all, with *include_deleted*) with their roles eagerly loaded."""
        user = self.user_model
        query = select(user).options(selectinload(user.user_roles).selectinload(UserRole.role))
        return query if include_deleted else query.where(user.deleted_at.is_(None))

    async def get_user(self, user_id: uuid.UUID, *, include_deleted: bool = False) -> UserCore | None:
        """Get a user by ID, tenant-filtered; None if absent, or deleted unless *include_deleted* (#20443)."""
        query = self._user_with_roles(include_deleted).where(self.user_model.id == user_id)
        query = self.apply_tenant_filter(query, self.user_model)
        result = await self.session.execute(query)
        return result.scalar_one_or_none()

    async def _resolve_ci(self, field: str, value: str) -> tuple[UserCore | None, int]:
        """The row whose *field* (``username`` or ``email``) equals *value*, plus the case-insensitive match count.

        Uniqueness is case-sensitive in the database, so legacy rows such as ``Bob`` and ``bob`` can
        coexist (#22425, #22504). With several matches only a row equal to *value* byte for byte is returned;
        with none exact the row is None and the count is above one. Never an arbitrary pick.
        """
        column = getattr(self.user_model, field)
        matches_value = email_matches(column, value) if field == "email" else func.lower(column) == value.lower()
        query = self._user_with_roles().where(matches_value)
        matches = list((await self.session.execute(query)).scalars().all())
        if len(matches) <= 1:
            return (matches[0] if matches else None), len(matches)
        exact = [u for u in matches if getattr(u, field) == value]
        return (exact[0] if len(exact) == 1 else None), len(matches)

    async def _get_by_field(self, field: str, value: str) -> UserCore | None:
        """Case-insensitive lookup that raises ``DuplicateUserError(field=...)`` on an ambiguous pair."""
        user, count = await self._resolve_ci(field, value)
        if user is None and count > 1:
            raise DuplicateUserError(f"{field.capitalize()} '{value}' matches several accounts", field=field)
        return user

    async def _get_by_field_for_auth(self, field: str, value: str) -> UserCore | None:
        """Auth lookup: an ambiguous pair with no exact match logs a warning and returns None, never a pick."""
        user, count = await self._resolve_ci(field, value)
        if user is None and count > 1:
            logger.warning(
                "Refusing login: %d case-variant %s accounts match %r, none exactly (#22425)", count, field, value
            )
        return user

    async def get_user_by_email(self, email: str) -> UserCore | None:
        """Get a user by email, case-insensitive; raises ``DuplicateUserError(field="email")`` on an ambiguous pair.

        Not tenant-filtered: login looks users up before a tenant is known; login uses
        ``get_user_by_email_for_auth``.
        """
        return await self._get_by_field("email", email)

    async def get_user_by_email_for_auth(self, email: str) -> UserCore | None:
        """Login lookup by email: an ambiguous case-variant pair is a normal auth failure (None plus a warning)."""
        return await self._get_by_field_for_auth("email", email)

    async def get_user_by_username(self, username: str) -> UserCore | None:
        """Get a user by username, case-insensitive; fails closed on an ambiguous case-variant pair.

        Not tenant-filtered. Raises ``DuplicateUserError`` when several accounts match case-insensitively and
        none matches exactly, so duplicate checks (rename) refuse rather than read "absent" (#22425).
        Login uses ``get_user_by_username_for_auth``.
        """
        return await self._get_by_field("username", username)

    async def get_user_by_username_for_auth(self, username: str) -> UserCore | None:
        """Login lookup: an ambiguous case-variant pair with no exact match is a normal auth failure.

        Logs a warning and returns None, never picking one row (that would let one account authenticate
        as the other). Rows are never rewritten; an operator resolves them via the approval queue.
        """
        return await self._get_by_field_for_auth("username", username)

    async def get_user_by_username_exact(self, username: str) -> UserCore | None:
        """The account a session token names: its username equals *username*, compared by the database as written.

        The same accounts as the login lookup sees (deleted ones are not among them), without its case folding.
        """
        query = self._user_with_roles().where(self.user_model.username == username)
        return (await self.session.execute(query)).scalar_one_or_none()

    async def _find_by_email_or_username(self, email: str, username: str) -> UserCore | None:
        """Find any user (deleted included) holding this email or username."""
        user = self.user_model
        result = await self.session.execute(
            select(user).where(
                or_(
                    email_matches(user.email, email),
                    func.lower(user.username) == username.lower(),
                )
            )
        )
        return result.scalars().first()  # any match is a duplicate; legacy case-variant pairs may be 2+

    async def _audit_log(
        self,
        action: str,
        resource_type: str,
        resource_id: uuid.UUID | None,
        details: dict[str, Any],
        outcome: str = "success",
    ) -> None:
        """Add an audit entry; the caller owns the transaction, so no flush."""
        audit_entry = audit_row(
            org_id=self.context.org_id,
            user_id=self.context.user_id,
            action=action,
            resource_type=resource_type,
            resource=resource_id,
            outcome=outcome,
            details=details,
        )
        self.session.add(audit_entry)
