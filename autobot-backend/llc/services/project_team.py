# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A project's manager, lead and members (#15766).

The reporting lines of a project are derived from these three, never stored per member, and they are additions to
line management: nothing here reads or writes ``llc_reporting_lines``. :meth:`ProjectTeamService.is_live` is the one
definition of an ended project; whatever reads project lines or project rights uses it.

Every write locks the project row first, so two writes to one team run one after the other, and a project that is
deleted meanwhile reads as not found.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.activity import ActorType
from ..models.enums import ActivityEventType, ProjectWorkStatus, RoleHolderType
from ..models.project_team import LLCProjectMember
from ..models.sprint import LLCProject
from .authz import require_company_admin, require_company_admin_unless_platform
from .base import LLCServiceBase
from .company_os.errors import CompanyOsError, CompanyOsNotFound
from .reporting_line import Holder, require_holder_in_company

ENDED_PROJECT_STATUSES = frozenset({ProjectWorkStatus.COMPLETED.value, ProjectWorkStatus.CANCELLED.value})
_MEMBER_TYPES = (RoleHolderType.USER.value, RoleHolderType.AGENT.value)


@dataclass(frozen=True)
class ProjectTeam:
    """Everyone named on one project."""

    manager: Optional[Holder]
    lead: Optional[Holder]
    members: Tuple[LLCProjectMember, ...]
    live: bool


@dataclass(frozen=True)
class ProjectEdge:
    """What one live project adds above a member: its manager, and above the manager its lead."""

    project_id: uuid.UUID
    manager: Optional[Holder]
    lead: Optional[Holder]


def designated_holder(user_id: Optional[uuid.UUID], agent_id: Optional[uuid.UUID]) -> Optional[Holder]:
    """The person or agent a pair of designation columns names, or None."""
    if user_id is not None:
        return Holder(type=RoleHolderType.USER.value, id=user_id)
    if agent_id is not None:
        return Holder(type=RoleHolderType.AGENT.value, id=agent_id)
    return None


def _named(holder: Optional[Holder]) -> Optional[str]:
    return None if holder is None else f"{holder.type}:{holder.id}"


def _require_member_type(holder: Holder) -> None:
    if holder.type not in _MEMBER_TYPES:
        raise CompanyOsError(f"a project holder must be a user or an agent, not {holder.type!r}")


def _member_column(holder_type: str):  # noqa: ANN202 -- a mapped column
    if holder_type == RoleHolderType.USER.value:
        return LLCProjectMember.holder_user_id
    return LLCProjectMember.holder_agent_id


class ProjectTeamService(LLCServiceBase):
    """Read and change who a project names. Every write needs an owner or admin of the company."""

    @staticmethod
    def is_live(project: LLCProject) -> bool:
        """False for an ended project: completed, cancelled, or out of the active lifecycle."""
        return project.status not in ENDED_PROJECT_STATUSES and project.lifecycle_state == "active"

    async def _project(
        self, session: AsyncSession, company_id: uuid.UUID, project_id: uuid.UUID, *, lock: bool = False
    ) -> LLCProject:
        """The company's project; another company's reads as one that does not exist."""
        stmt = select(LLCProject).where(LLCProject.id == project_id, LLCProject.company_id == company_id)
        if lock:
            # FOR NO KEY UPDATE: team writes wait for each other and for a delete, while sprints and work items can
            # still be added. Re-read over the caller's copy, so "before" is what the lock holds.
            stmt = stmt.with_for_update(key_share=True).execution_options(populate_existing=True)
        project = (await session.execute(stmt)).scalar_one_or_none()
        if project is None:
            raise CompanyOsNotFound("Project not found")
        return project

    async def locked_project(self, session: AsyncSession, company_id: uuid.UUID, project_id: uuid.UUID) -> LLCProject:
        """The company's project, re-read and locked until the caller's transaction ends."""
        return await self._project(session, company_id, project_id, lock=True)

    async def team(self, session: AsyncSession, company_id: uuid.UUID, project_id: uuid.UUID) -> ProjectTeam:
        project = await self._project(session, company_id, project_id)
        stmt = (
            select(LLCProjectMember)
            .where(LLCProjectMember.company_id == company_id, LLCProjectMember.project_id == project_id)
            .order_by(LLCProjectMember.created_at, LLCProjectMember.id)
        )
        return ProjectTeam(
            manager=designated_holder(project.manager_user_id, project.manager_agent_id),
            lead=designated_holder(project.lead_user_id, project.lead_agent_id),
            members=tuple((await session.execute(stmt)).scalars().all()),
            live=self.is_live(project),
        )

    async def set_manager(
        self,
        session: AsyncSession,
        company_id: uuid.UUID,
        project_id: uuid.UUID,
        holder: Optional[Holder],
        *,
        actor_user_id: uuid.UUID,
    ) -> None:
        """Name, replace or (None) clear the project manager."""
        event = ActivityEventType.PROJECT_MANAGER_SET
        await self._designate(session, company_id, project_id, "manager", holder, event, actor_user_id)

    async def set_lead(
        self,
        session: AsyncSession,
        company_id: uuid.UUID,
        project_id: uuid.UUID,
        holder: Optional[Holder],
        *,
        actor_user_id: uuid.UUID,
        platform_admin: bool = False,
    ) -> None:
        """Name, replace or (None) clear the project lead. Their role in the company is not looked at."""
        event = ActivityEventType.PROJECT_LEAD_SET
        await self._designate(
            session, company_id, project_id, "lead", holder, event, actor_user_id, platform_admin=platform_admin
        )

    async def _designate(
        self,
        session: AsyncSession,
        company_id: uuid.UUID,
        project_id: uuid.UUID,
        position: str,
        holder: Optional[Holder],
        event: ActivityEventType,
        actor_user_id: uuid.UUID,
        *,
        platform_admin: bool = False,
    ) -> None:
        # The actor's membership row is locked before the project row, so the role cannot be taken away mid-write.
        await require_company_admin_unless_platform(
            session, company_id, actor_user_id, platform_admin=platform_admin, for_update=True
        )
        if holder is not None:
            _require_member_type(holder)
            await require_holder_in_company(session, company_id, holder, f"project {position}")
        project = await self._project(session, company_id, project_id, lock=True)
        user_id, agent_id = getattr(project, f"{position}_user_id"), getattr(project, f"{position}_agent_id")
        before = designated_holder(user_id, agent_id)
        # Both columns filled names two holders: the write goes ahead and clears the one not named.
        if before == holder and (user_id is None or agent_id is None):
            return
        for holder_type in _MEMBER_TYPES:
            value = holder.id if holder is not None and holder.type == holder_type else None
            setattr(project, f"{position}_{holder_type}_id", value)
        await session.flush()
        await self._record(
            session, project, event, actor_user_id, {position: _named(before)}, {position: _named(holder)}
        )

    async def add_member(
        self,
        session: AsyncSession,
        company_id: uuid.UUID,
        project_id: uuid.UUID,
        holder: Holder,
        *,
        actor_user_id: uuid.UUID,
    ) -> LLCProjectMember:
        """Put a person or agent on the project; a member already there is returned unchanged."""
        await require_company_admin(session, company_id, actor_user_id, for_update=True)
        _require_member_type(holder)
        await require_holder_in_company(session, company_id, holder, "project member")
        project = await self._project(session, company_id, project_id, lock=True)
        found = await session.execute(
            select(LLCProjectMember).where(
                LLCProjectMember.company_id == company_id,
                LLCProjectMember.project_id == project_id,
                LLCProjectMember.holder_type == holder.type,
                _member_column(holder.type) == holder.id,
            )
        )
        member = found.scalar_one_or_none()
        if member is not None:
            return member
        member = LLCProjectMember(
            id=uuid.uuid4(),
            company_id=company_id,
            project_id=project_id,
            holder_type=holder.type,
            holder_user_id=holder.id if holder.type == RoleHolderType.USER.value else None,
            holder_agent_id=holder.id if holder.type == RoleHolderType.AGENT.value else None,
            added_by_user_id=actor_user_id,
        )
        session.add(member)
        await session.flush()
        await session.refresh(member)
        added = {"member": _named(holder)}
        await self._record(session, project, ActivityEventType.PROJECT_MEMBER_ADDED, actor_user_id, None, added)
        return member

    async def remove_member(
        self,
        session: AsyncSession,
        company_id: uuid.UUID,
        project_id: uuid.UUID,
        member_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID,
    ) -> None:
        """Take a member off the project; :class:`CompanyOsNotFound` when this project has no such member."""
        await require_company_admin(session, company_id, actor_user_id, for_update=True)
        project = await self._project(session, company_id, project_id, lock=True)
        found = await session.execute(
            select(LLCProjectMember).where(
                LLCProjectMember.id == member_id,
                LLCProjectMember.company_id == company_id,
                LLCProjectMember.project_id == project_id,
            )
        )
        member = found.scalar_one_or_none()
        if member is None:
            raise CompanyOsNotFound("Project member not found")
        removed = {"member": f"{member.holder_type}:{member.holder_id}"}
        await session.delete(member)
        await session.flush()
        await self._record(session, project, ActivityEventType.PROJECT_MEMBER_REMOVED, actor_user_id, removed, None)

    async def project_edges_of(self, session: AsyncSession, company_id: uuid.UUID, holder: Holder) -> List[ProjectEdge]:
        """The lines live projects add above *holder* as a member. Derived on every call."""
        stmt = (
            select(LLCProject)
            .join(LLCProjectMember, LLCProjectMember.project_id == LLCProject.id)
            .where(
                LLCProject.company_id == company_id,
                LLCProjectMember.company_id == company_id,
                LLCProjectMember.holder_type == holder.type,
                _member_column(holder.type) == holder.id,
            )
            .order_by(LLCProject.id)
        )
        return [
            ProjectEdge(
                project_id=project.id,
                manager=designated_holder(project.manager_user_id, project.manager_agent_id),
                lead=designated_holder(project.lead_user_id, project.lead_agent_id),
            )
            for project in (await session.execute(stmt)).scalars().all()
            if self.is_live(project)
        ]

    async def leads_over_manager(self, session: AsyncSession, company_id: uuid.UUID, holder: Holder) -> List[Holder]:
        """The leads of the live projects *holder* is the manager of. Derived on every call."""
        column = LLCProject.manager_user_id if holder.type == RoleHolderType.USER.value else LLCProject.manager_agent_id
        stmt = (
            select(LLCProject).where(LLCProject.company_id == company_id, column == holder.id).order_by(LLCProject.id)
        )
        leads = (
            designated_holder(project.lead_user_id, project.lead_agent_id)
            for project in (await session.execute(stmt)).scalars().all()
            if self.is_live(project)
        )
        return [lead for lead in leads if lead is not None and lead != holder]

    async def _record(
        self,
        session: AsyncSession,
        project: LLCProject,
        event: ActivityEventType,
        actor_user_id: uuid.UUID,
        before: Optional[dict],
        after: Optional[dict],
    ) -> None:
        await self.activity_log.record(
            session=session,
            company_id=str(project.company_id),
            actor_type=ActorType.USER,
            actor_id=str(actor_user_id),
            event_type=event,
            entity_type="llc_project",
            entity_id=str(project.id),
            before=before,
            after=after,
        )


__all__ = ["ENDED_PROJECT_STATUSES", "ProjectEdge", "ProjectTeam", "ProjectTeamService", "designated_holder"]
