# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Canonical Organization Service shared by both backends (#12647).

`organization_service.py` was byte-identical across `autobot-backend` and
`autobot-slm-backend` — 545 duplicated lines — but unlike `team_service.py`
(#13164) it could not simply be relocated: it queries the **concrete**
`Organization` and `User` models at runtime, and those deliberately stay
backend-local under the abstract-core decision on #12645/#12647 (backend
carries company and PM-sync columns and activity relationships that SLM must not
gain).

Importing them from here would invert the dependency — `autobot_shared`
reaching into a backend-local package — which is precisely what this umbrella
exists to remove, not create.

Per the owner's decision, the concrete models are **injected** instead: each
backend subclasses this service and binds its own `organization_model` and
`user_model`. `Team` needs no injection; it is already one shared class
(#13130).

Business logic for organization (tenant) management operations.
Used in multi_company and provider deployment modes.
"""

import uuid
from typing import Any, ClassVar, List

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.after_commit import defer_until_commit
from autobot_shared.logging_manager import get_logger
from autobot_shared.membership_epoch import MembershipEpochBump
from autobot_shared.slug import url_slug
from autobot_shared.time_utils import now_utc
from autobot_shared.user_management.audit_rows import audit_row
from autobot_shared.user_management.base_service import BaseService, TenantContext
from autobot_shared.user_management.models.audit import (
    AuditResourceType,
    IdentityAuditAction,
)
from autobot_shared.user_management.models.organization import OrganizationCore
from autobot_shared.user_management.models.team import Team
from autobot_shared.user_management.models.user import UserCore
from autobot_shared.user_management.org_member_revocation import queue_member_token_revocation
from autobot_shared.user_management.user_limit import NO_USER_LIMIT, count_active_users

logger = get_logger(__name__)


class OrganizationServiceError(Exception):
    """Base exception for organization service errors."""


class OrganizationNotFoundError(OrganizationServiceError):
    """Raised when organization is not found."""


class DuplicateOrganizationError(OrganizationServiceError):
    """Raised when attempting to create a duplicate organization."""


class OrganizationLimitError(OrganizationServiceError):
    """Raised when organization limits are exceeded."""


class OrganizationDeletionRefusedError(OrganizationServiceError):
    """An installed package forbids the deletion, or its part of it cannot be done (#24103)."""

    #: What a route may tell the caller; a package that refuses says why in its own words.
    public_detail = "A part of AutoBot that has to take part in the deletion is not available. Nothing was deleted."


def organization_is_on(organization_model: type[OrganizationCore]) -> tuple[Any, Any]:
    """The conditions of an organization that is neither deactivated nor deleted, for a ``where`` or an ``and_``."""
    return organization_model.is_active.is_(True), organization_model.deleted_at.is_(None)


class OrganizationService(BaseService):
    """
    Organization management service.

    Provides CRUD operations for organizations (tenants) with
    quota management for provider mode.

    Abstract in one respect: it never names the concrete `Organization` and
    `User` classes, because those differ per backend (#12647). Each backend
    subclasses this and binds them::

        class OrganizationService(SharedOrganizationService):
            organization_model = Organization
            user_model = User

    `Team` is not injected — it is already a single shared class (#13130).
    """

    #: Concrete ``Organization`` mapping for this backend. Bound by the
    #: subclass; a subclass of ``OrganizationCore``.
    organization_model: ClassVar[type[OrganizationCore]]

    #: Concrete ``User`` mapping for this backend. Bound by the subclass; a
    #: subclass of ``UserCore``.
    user_model: ClassVar[type[UserCore]]

    def __init__(self, session: AsyncSession, context: TenantContext | None = None):
        """Initialize organization service.

        Raises:
            TypeError: If the subclass did not bind both model classes. Failing
                here beats failing later inside a query with an
                ``AttributeError`` that does not name the real cause.
        """
        for attr in ("organization_model", "user_model"):
            if getattr(type(self), attr, None) is None:
                raise TypeError(
                    f"{type(self).__name__} must bind '{attr}' — see "
                    "autobot_shared/user_management/organization_service.py (#12647)"
                )
        super().__init__(session, context)

    # -------------------------------------------------------------------------
    # Organization CRUD Operations
    # -------------------------------------------------------------------------

    async def create_organization(
        self,
        name: str,
        slug: str | None = None,
        description: str | None = None,
        settings: dict | None = None,
        max_users: int = -1,
    ) -> OrganizationCore:
        """
        Create a new organization.

        Args:
            name: Organization name
            slug: URL-safe slug (auto-generated if not provided)
            description: Organization description
            settings: Organization settings JSON
            max_users: Maximum users allowed (-1 for unlimited)

        Returns:
            Created Organization instance

        Raises:
            DuplicateOrganizationError: If slug already exists
        """
        self._require_platform_admin()

        slug = await self._validate_and_prepare_slug(name, slug)
        org = self._build_organization_entity(name, slug, description, settings, max_users)

        self.session.add(org)
        await self.session.flush()

        await self._audit_log(
            action=IdentityAuditAction.ORG_CREATED,
            resource_type=AuditResourceType.ORGANIZATION,
            resource_id=org.id,
            org_id=org.id,
            details={
                "name": name,
                "slug": slug,
            },
        )

        logger.info("Created organization: %s (id=%s, slug=%s)", name, org.id, slug)
        return org

    async def get_organization(
        self, org_id: uuid.UUID, *, include_deleted: bool = False, for_update: bool = False
    ) -> OrganizationCore | None:
        """Get an organization by ID; None if absent, or soft-deleted unless *include_deleted* (#20443).

        *for_update* locks the row until the transaction ends and reads it as it then is.
        """
        query = select(self.organization_model).where(self.organization_model.id == org_id)
        if not include_deleted:
            query = query.where(self.organization_model.deleted_at.is_(None))
        if for_update:
            query = query.with_for_update(key_share=True).execution_options(populate_existing=True)
        return (await self.session.execute(query)).scalar_one_or_none()

    async def get_organization_by_slug(self, slug: str) -> OrganizationCore | None:
        """
        Get organization by slug.

        Args:
            slug: Organization slug (case-insensitive)

        Returns:
            Organization instance or None
        """
        result = await self.session.execute(
            select(self.organization_model)
            .where(func.lower(self.organization_model.slug) == slug.lower())
            .where(self.organization_model.deleted_at.is_(None))
        )
        return result.scalar_one_or_none()

    async def list_organizations(
        self,
        limit: int = 50,
        offset: int = 0,
        include_inactive: bool = False,
        search: str | None = None,
    ) -> tuple[List[OrganizationCore], int]:
        """
        List organizations with pagination.

        Args:
            limit: Maximum number of organizations to return
            offset: Number of organizations to skip
            include_inactive: Include inactive organizations
            search: Search term for name or slug

        Returns:
            Tuple of (organizations list, total count)
        """
        self._require_platform_admin()

        shown: tuple[Any, ...] = (self.organization_model.deleted_at.is_(None),)
        if not include_inactive:
            shown = organization_is_on(self.organization_model)
        base_query = select(self.organization_model).where(*shown)

        if search:
            search_pattern = f"%{search}%"
            base_query = base_query.where(
                or_(
                    self.organization_model.name.ilike(search_pattern),
                    self.organization_model.slug.ilike(search_pattern),
                )
            )

        # Get total count
        count_query = select(func.count()).select_from(base_query.subquery())
        count_result = await self.session.execute(count_query)
        total = count_result.scalar() or 0

        # Get paginated results
        query = base_query.order_by(self.organization_model.name).limit(limit).offset(offset)

        result = await self.session.execute(query)
        orgs = list(result.scalars().all())

        return orgs, total

    async def update_organization(
        self,
        org_id: uuid.UUID,
        name: str | None = None,
        description: str | None = None,
        settings: dict | None = None,
        max_users: int | None = None,
    ) -> OrganizationCore:
        """
        Update organization.

        Args:
            org_id: Organization ID to update
            name: New name (optional)
            description: New description (optional)
            settings: New settings (optional)
            max_users: New max users (optional)

        Returns:
            Updated Organization instance

        Raises:
            OrganizationNotFoundError: If organization not found
        """
        org = await self.get_organization(org_id)
        if not org:
            raise OrganizationNotFoundError(f"Organization {org_id} not found")

        changes = self._apply_organization_updates(org, name, description, settings, max_users)
        await self.session.flush()

        if changes:
            await self._audit_log(
                action=IdentityAuditAction.ORG_UPDATED,
                resource_type=AuditResourceType.ORGANIZATION,
                resource_id=org_id,
                org_id=org_id,
                details={"changes": changes},
            )

        return org

    async def deactivate_organization(self, org_id: uuid.UUID) -> bool:
        """
        Deactivate an organization and, once it commits, void its members' earlier tokens (#20443).

        A member added after this is not covered (see ``org_member_revocation``).

        Args:
            org_id: Organization ID to deactivate

        Returns:
            True if deactivated
        """
        await self._switch_organization(org_id, False)
        revocation = await queue_member_token_revocation(self.session, self.user_model, org_id)
        await self._audit_log(
            action=IdentityAuditAction.ORG_UPDATED,
            resource_type=AuditResourceType.ORGANIZATION,
            resource_id=org_id,
            org_id=org_id,
            details={"action": "deactivated", **revocation},
        )

        logger.info("Deactivated organization: %s", org_id)
        return True

    async def activate_organization(self, org_id: uuid.UUID) -> bool:
        """Turn an organization on again; raises ``OrganizationNotFoundError`` (#24094).

        No token marker is written or removed, so the tokens that the deactivation voided stay void.
        """
        await self._switch_organization(org_id, True)
        await self._audit_log(
            action=IdentityAuditAction.ORG_UPDATED,
            resource_type=AuditResourceType.ORGANIZATION,
            resource_id=org_id,
            org_id=org_id,
            details={"action": "activated"},
        )

        logger.info("Activated organization: %s", org_id)
        return True

    async def _switch_organization(self, org_id: uuid.UUID, active: bool) -> None:
        """Set ``is_active`` under a lock on the row, so that two opposite switches take turns (#24094)."""
        self._require_platform_admin()

        org = await self.get_organization(org_id, for_update=True)
        if not org:
            raise OrganizationNotFoundError(f"Organization {org_id} not found")

        org.is_active = active
        org.updated_at = now_utc()
        await self.session.flush()
        defer_until_commit(self.session, MembershipEpochBump(org_id), scope=True)  # team lookups follow it (#20443)

    async def before_deletion(self, org_id: uuid.UUID) -> None:
        """What packages on top of the base do, or forbid, before an organization goes. A backend that has any overrides
        it; whatever it raises keeps the organization (#24103)."""

    async def delete_organization(self, org_id: uuid.UUID, hard_delete: bool = False) -> bool:
        """
        Delete an organization and, once it commits, void its members' earlier tokens (#20443).

        The members are read before a hard delete cascades them away. A member added later is not covered.
        A soft delete repeated on a soft-deleted organisation queues the markers again (a retry, #20443).

        Args:
            org_id: Organization ID to delete
            hard_delete: If True, permanently delete

        Returns:
            True if deleted
        """
        self._require_platform_admin()

        org = await self.get_organization(org_id, include_deleted=not hard_delete)
        if not org:
            raise OrganizationNotFoundError(f"Organization {org_id} not found")

        if org.deleted_at is None:  # a repeat has done it before
            await self.before_deletion(org_id)
        revocation = await queue_member_token_revocation(self.session, self.user_model, org_id)
        if hard_delete:
            await self.session.delete(org)  # cascades the org's teams, users and memberships
        else:
            org.deleted_at = org.deleted_at or now_utc()
            org.is_active = False
        defer_until_commit(self.session, MembershipEpochBump(org_id), scope=True)  # team lookups hide it; #19670

        await self.session.flush()

        await self._audit_log(
            action=IdentityAuditAction.ORG_DELETED,
            resource_type=AuditResourceType.ORGANIZATION,
            resource_id=org_id,
            org_id=None if hard_delete else org_id,  # a foreign key: no row is left for it to name
            details={"hard_delete": hard_delete, "name": org.name, **revocation},
        )

        logger.info("Deleted organization: %s (hard=%s)", org_id, hard_delete)
        return True

    # -------------------------------------------------------------------------
    # Quota Management
    # -------------------------------------------------------------------------

    async def get_user_count(self, org_id: uuid.UUID) -> int:
        """
        Get the number of active users in an organization.

        Args:
            org_id: Organization ID

        Returns:
            Number of active users
        """
        return await count_active_users(self.session, self.user_model, org_id)

    async def get_team_count(self, org_id: uuid.UUID) -> int:
        """
        Get the number of teams in an organization.

        Args:
            org_id: Organization ID

        Returns:
            Number of teams
        """
        result = await self.session.execute(
            select(func.count()).select_from(Team).where(Team.org_id == org_id).where(Team.deleted_at.is_(None))
        )
        return result.scalar() or 0

    async def can_add_user(self, org_id: uuid.UUID) -> bool:
        """
        Check if organization can add more users, for display. ``refuse_beyond_user_limit`` keeps to the limit.

        Args:
            org_id: Organization ID

        Returns:
            True if user can be added
        """
        org = await self.get_organization(org_id)
        if not org:
            return False

        if org.max_users == NO_USER_LIMIT:
            return True

        current_count = await self.get_user_count(org_id)
        return current_count < org.max_users

    async def get_organization_stats(self, org_id: uuid.UUID) -> dict:
        """
        Get organization statistics.

        Args:
            org_id: Organization ID

        Returns:
            Dict with organization statistics
        """
        org = await self.get_organization(org_id)
        if not org:
            raise OrganizationNotFoundError(f"Organization {org_id} not found")

        # One after the other: a session cannot run two queries at the same time (#24086).
        user_count = await self.get_user_count(org_id)
        team_count = await self.get_team_count(org_id)
        can_add = await self.can_add_user(org_id)

        return {
            "organization_id": str(org_id),
            "name": org.name,
            "slug": org.slug,
            "users": {
                "current": user_count,
                "max": org.max_users if org.max_users != NO_USER_LIMIT else "unlimited",
                "can_add": can_add,
            },
            "teams": {
                "current": team_count,
            },
            "is_active": org.is_active,
            "created_at": org.created_at.isoformat() if org.created_at else None,
        }

    # -------------------------------------------------------------------------
    # Private Helpers
    # -------------------------------------------------------------------------

    async def _validate_and_prepare_slug(self, name: str, slug: str | None) -> str:
        """
        Validate slug uniqueness and generate if not provided.

        Args:
            name: Organization name for slug generation
            slug: Optional provided slug

        Returns:
            Validated unique slug

        Raises:
            DuplicateOrganizationError: If slug already exists

        Issue #620.
        """
        if not slug:
            slug = self._generate_slug(name)

        existing = await self.get_organization_by_slug(slug)
        if existing:
            raise DuplicateOrganizationError(f"Organization with slug '{slug}' already exists")
        return slug

    def _build_organization_entity(
        self,
        name: str,
        slug: str,
        description: str | None,
        settings: dict | None,
        max_users: int,
    ) -> OrganizationCore:
        """The new, active organization, ready to be added (#620)."""
        return self.organization_model(
            id=uuid.uuid4(),
            name=name,
            slug=slug,
            description=description,
            settings=settings or {},
            max_users=max_users,
            is_active=True,
        )

    def _apply_organization_updates(
        self,
        org: OrganizationCore,
        name: str | None,
        description: str | None,
        settings: dict | None,
        max_users: int | None,
    ) -> dict[str, dict[str, str | int | None]]:
        """Apply the given fields to *org*; return what changed, for the audit log (#620)."""
        changes: dict[str, dict[str, str | int | None]] = {}  # heterogeneous; inference locks it wrong (#15134)

        if name and name != org.name:
            changes["name"] = {"old": org.name, "new": name}
            org.name = name

        if description is not None:
            changes["description"] = {"old": org.description, "new": description}
            org.description = description

        if settings is not None:
            org.settings = settings

        if max_users is not None:
            changes["max_users"] = {"old": org.max_users, "new": max_users}
            org.max_users = max_users

        org.updated_at = now_utc()
        return changes

    def _generate_slug(self, name: str) -> str:
        """Generate a URL-safe slug from *name* (#18093).

        The rule is `autobot_shared.slug.slugify`, shared with
        the other places that make one from a name. This site gains two
        behaviours it did not have: an NFKD fold, so "Zurich" rather than "z-rich" for
        "Zürich", and a strip after truncation, so a cut mid-run no longer leaves a
        trailing hyphen.
        """
        return url_slug(name)  # 100 is slugify's default cap

    async def _audit_log(
        self,
        action: str,
        resource_type: str,
        resource_id: uuid.UUID | None,
        org_id: uuid.UUID | None,
        details: dict,
        outcome: str = "success",
    ) -> None:
        """Create audit log entry; an actor deleted along with their organization is named as text only."""
        actor, users = self.context.user_id, self.user_model
        if actor and org_id is None and not await self.session.scalar(select(users.id).where(users.id == actor)):
            actor = None
        audit_entry = audit_row(
            org_id=org_id,
            user_id=actor,
            actor=str(self.context.user_id) if self.context.user_id else None,
            action=action,
            resource_type=resource_type,
            resource=resource_id,
            outcome=outcome,
            details=details,
        )
        audit_entry.org_ref = str(resource_id) if resource_id else None  # names it for good, also a deleted one
        self.session.add(audit_entry)
