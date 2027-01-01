# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What on a project carries authority: its lead, status and lifecycle (#15765).

The lead is above the project manager, and an ended project gives no rights, so changing any of these needs an
owner or admin of the company. The rest of a project stays open to its members.
"""

from __future__ import annotations

import uuid
from typing import Optional

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.http_refusal import http_refusal
from user_management.services import TenantContext

from ..models.sprint import LLCProject
from ..services.authz import NotAuthorisedError, require_company_admin_unless_platform
from ..services.company_os.errors import CompanyOsError
from ..services.project_team import ProjectTeamService, designated_holder
from ..services.reporting_line import Holder
from ._common import actor_id, forbidden

_LEAD_FIELDS = ("lead_user_id", "lead_agent_id")


async def require_project_authority(
    session: AsyncSession, ctx: TenantContext, current_user: dict, company_id: uuid.UUID
) -> None:
    """403 unless the caller is a platform admin or owner/admin here; the membership row stays locked."""
    try:
        await require_company_admin_unless_platform(
            session, company_id, actor_id(current_user), platform_admin=ctx.is_platform_admin, for_update=True
        )
    except NotAuthorisedError as exc:
        raise forbidden(exc) from exc


async def authorised_project(
    session: AsyncSession, ctx: TenantContext, current_user: dict, project: LLCProject
) -> LLCProject:
    """*project* re-read under lock, for a caller who may change its lead, status or lifecycle."""
    await require_project_authority(session, ctx, current_user, project.company_id)
    return await ProjectTeamService().locked_project(session, project.company_id, project.id)


def requested_lead(user_id: Optional[uuid.UUID], agent_id: Optional[uuid.UUID]) -> Optional[Holder]:
    """The one lead these two ids name, or None; 422 when they name two."""
    if user_id is not None and agent_id is not None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="A project has one lead")
    return designated_holder(user_id, agent_id)


async def name_project_lead(
    session: AsyncSession, ctx: TenantContext, current_user: dict, project: LLCProject, holder: Optional[Holder]
) -> None:
    """The one way a project route writes the lead: ``ProjectTeamService.set_lead``, which checks and records it."""
    try:
        await ProjectTeamService().set_lead(
            session,
            project.company_id,
            project.id,
            holder,
            actor_user_id=actor_id(current_user),
            platform_admin=ctx.is_platform_admin,
        )
    except NotAuthorisedError as exc:
        raise forbidden(exc) from exc
    except CompanyOsError as exc:
        raise http_refusal(status.HTTP_422_UNPROCESSABLE_CONTENT, exc, scope="project_authority.lead") from exc


async def apply_project_patch(
    session: AsyncSession, ctx: TenantContext, current_user: dict, project: LLCProject, body: object
) -> None:
    """Write a PATCH body to *project*. A lead or status that really changes needs project authority.

    A value sent as it already is gets written by nobody, so a member who echoes the status back cannot undo a
    change made meanwhile.
    """
    sent = body.model_dump(exclude_unset=True)
    changed_lead = [f for f in _LEAD_FIELDS if f in sent and sent[f] != getattr(project, f)]
    changes_status = "status" in sent and sent["status"] != project.status
    if changed_lead or changes_status:
        project = await authorised_project(session, ctx, current_user, project)
    if changed_lead:
        named = [f for f in _LEAD_FIELDS if sent.get(f) is not None]
        kept = {f: sent.get(f, getattr(project, f)) for f in _LEAD_FIELDS}
        if len(named) == 1:
            kept = {f: sent[f] if f in named else None for f in _LEAD_FIELDS}
        holder = requested_lead(kept["lead_user_id"], kept["lead_agent_id"])
        await name_project_lead(session, ctx, current_user, project, holder)
    skip = set(_LEAD_FIELDS) if changes_status else {*_LEAD_FIELDS, "status"}
    body.apply_to(project, skip=frozenset(skip))
