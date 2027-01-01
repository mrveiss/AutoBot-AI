# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Capabilities held inside one project (#15767): which project an entity belongs to, and who may act there.

One resolution for every entity type. A type takes part by naming its model in :data:`PROJECT_SCOPED`; a type that
is not named, and an entity with no project, are outside every grant. A grant counts while its project is live and
its holder is in the company.

Only :data:`GRANTABLE_CAPABILITIES` can be stored. Nothing here can confer a company-wide permission: the
vocabulary is its own, and no ``admin.*`` name is in it.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from types import MappingProxyType
from typing import List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.activity import ActorType
from ..models.contact import LLCContact
from ..models.enums import ActivityEventType, RoleHolderType
from ..models.project_grant import LLCProjectGrant
from ..models.sprint import LLCProject
from ..models.work_item import LLCWorkItem
from .authz import require_company_admin
from .base import LLCServiceBase
from .company_os.errors import CompanyOsError, CompanyOsNotFound
from .project_team import ProjectTeamService, designated_holder
from .reporting_line import Holder, holder_in_company, require_holder_in_company

#: Entity type to the model whose ``project_id`` says which project a row belongs to.
PROJECT_SCOPED = MappingProxyType({"contact": LLCContact, "work_item": LLCWorkItem})
#: What an owner or admin can grant. A capability belongs here only once a route asks for it.
GRANTABLE_CAPABILITIES = frozenset({"contact.write"})
#: Held by a live project's manager without a grant (#15766). Reporting lines do not confer it.
MANAGER_READ_CAPABILITY = "work_item.read"


async def project_of(
    session: AsyncSession, company_id: uuid.UUID, entity_type: str, entity_id: uuid.UUID
) -> Optional[uuid.UUID]:
    """The project the entity belongs to, or None: an unknown type, another company's row, or no project."""
    model = PROJECT_SCOPED.get(entity_type)
    if model is None:
        return None
    stmt = select(model.project_id).where(model.id == entity_id, model.company_id == company_id)
    return (await session.execute(stmt)).scalar_one_or_none()


def _holder_column(holder_type: str):  # noqa: ANN202 -- a mapped column
    if holder_type == RoleHolderType.USER.value:
        return LLCProjectGrant.holder_user_id
    return LLCProjectGrant.holder_agent_id


def _active_grant(company_id: uuid.UUID, project_id: uuid.UUID, holder: Holder, capability: str):  # noqa: ANN202
    return select(LLCProjectGrant).where(
        LLCProjectGrant.company_id == company_id,
        LLCProjectGrant.project_id == project_id,
        LLCProjectGrant.holder_type == holder.type,
        _holder_column(holder.type) == holder.id,
        LLCProjectGrant.capability == capability,
        LLCProjectGrant.revoked_at.is_(None),
    )


async def holds_capability(
    session: AsyncSession, company_id: uuid.UUID, holder: Holder, project_id: Optional[uuid.UUID], capability: str
) -> bool:
    """Whether *holder* may do *capability* on the entities of this project. No project means no."""
    if project_id is None or not await holder_in_company(session, company_id, holder):
        return False
    stmt = select(LLCProject).where(LLCProject.id == project_id, LLCProject.company_id == company_id)
    project = (await session.execute(stmt)).scalar_one_or_none()
    if project is None or not ProjectTeamService.is_live(project):
        return False
    if capability == MANAGER_READ_CAPABILITY:
        return designated_holder(project.manager_user_id, project.manager_agent_id) == holder
    return (await session.execute(_active_grant(company_id, project_id, holder, capability))).first() is not None


class ProjectGrantService(LLCServiceBase):
    """Issue, list and revoke a project's grants. Issuing and revoking need an owner or admin of the company."""

    async def list_active(
        self, session: AsyncSession, company_id: uuid.UUID, project_id: uuid.UUID
    ) -> List[LLCProjectGrant]:
        stmt = (
            select(LLCProjectGrant)
            .where(
                LLCProjectGrant.company_id == company_id,
                LLCProjectGrant.project_id == project_id,
                LLCProjectGrant.revoked_at.is_(None),
            )
            .order_by(LLCProjectGrant.created_at, LLCProjectGrant.id)
        )
        return list((await session.execute(stmt)).scalars().all())

    async def issue(
        self,
        session: AsyncSession,
        company_id: uuid.UUID,
        project_id: uuid.UUID,
        holder: Holder,
        capability: str,
        *,
        actor_user_id: uuid.UUID,
    ) -> LLCProjectGrant:
        """Grant *capability* on the project; a grant already held is returned unchanged."""
        await require_company_admin(session, company_id, actor_user_id, for_update=True)
        if capability not in GRANTABLE_CAPABILITIES:
            raise CompanyOsError(f"capability must be one of {sorted(GRANTABLE_CAPABILITIES)}")
        if holder.type not in (RoleHolderType.USER.value, RoleHolderType.AGENT.value):
            raise CompanyOsError(f"a grant holder must be a user or an agent, not {holder.type!r}")
        await require_holder_in_company(session, company_id, holder, "grant holder")
        project = await ProjectTeamService().locked_project(session, company_id, project_id)
        if not ProjectTeamService.is_live(project):
            raise CompanyOsError("the project has ended")
        held = (await session.execute(_active_grant(company_id, project_id, holder, capability))).scalar_one_or_none()
        if held is not None:
            return held
        grant = LLCProjectGrant(
            id=uuid.uuid4(),
            company_id=company_id,
            project_id=project_id,
            holder_type=holder.type,
            holder_user_id=holder.id if holder.type == RoleHolderType.USER.value else None,
            holder_agent_id=holder.id if holder.type == RoleHolderType.AGENT.value else None,
            capability=capability,
            granted_by_user_id=actor_user_id,
        )
        session.add(grant)
        await session.flush()
        await session.refresh(grant)
        await self._record(session, grant, ActivityEventType.PROJECT_GRANT_ISSUED, actor_user_id)
        return grant

    async def revoke(
        self,
        session: AsyncSession,
        company_id: uuid.UUID,
        project_id: uuid.UUID,
        grant_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID,
    ) -> None:
        """End a grant; :class:`CompanyOsNotFound` when this project has no such active grant."""
        await require_company_admin(session, company_id, actor_user_id, for_update=True)
        await ProjectTeamService().locked_project(session, company_id, project_id)
        stmt = select(LLCProjectGrant).where(
            LLCProjectGrant.id == grant_id,
            LLCProjectGrant.company_id == company_id,
            LLCProjectGrant.project_id == project_id,
            LLCProjectGrant.revoked_at.is_(None),
        )
        grant = (await session.execute(stmt)).scalar_one_or_none()
        if grant is None:
            raise CompanyOsNotFound("Project grant not found")
        grant.revoked_at = datetime.now(timezone.utc)
        await session.flush()
        await self._record(session, grant, ActivityEventType.PROJECT_GRANT_REVOKED, actor_user_id)

    async def end_all_of(
        self, session: AsyncSession, company_id: uuid.UUID, holder: Holder, *, actor_user_id: object
    ) -> None:
        """Revoke every active grant *holder* has in the company: leaving ends them, rejoining restores none.

        The caller has authorised the removal.
        """
        stmt = select(LLCProjectGrant).where(
            LLCProjectGrant.company_id == company_id,
            LLCProjectGrant.holder_type == holder.type,
            _holder_column(holder.type) == holder.id,
            LLCProjectGrant.revoked_at.is_(None),
        )
        for grant in (await session.execute(stmt)).scalars().all():
            grant.revoked_at = datetime.now(timezone.utc)
            await session.flush()
            await self._record(session, grant, ActivityEventType.PROJECT_GRANT_REVOKED, actor_user_id)

    async def _record(
        self, session: AsyncSession, grant: LLCProjectGrant, event: ActivityEventType, actor_user_id: object
    ) -> None:
        detail = {"holder": f"{grant.holder_type}:{grant.holder_id}", "capability": grant.capability}
        issued = event is ActivityEventType.PROJECT_GRANT_ISSUED
        await self.activity_log.record(
            session=session,
            company_id=str(grant.company_id),
            actor_type=ActorType.USER,
            actor_id=str(actor_user_id),
            event_type=event,
            entity_type="llc_project",
            entity_id=str(grant.project_id),
            before=None if issued else detail,
            after=detail if issued else None,
        )
