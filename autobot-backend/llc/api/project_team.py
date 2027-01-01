# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A project's manager, lead and members (#15766).

Routes:
  GET    /projects/{project_id}/team                      — any user of the project's company
  PUT    /projects/{project_id}/team/manager              — company owner or admin
  PUT    /projects/{project_id}/team/lead                 — company owner or admin
  POST   /projects/{project_id}/team/members              — company owner or admin
  DELETE /projects/{project_id}/team/members/{member_id}  — company owner or admin

The company is the project's own, never the body's, and a project of another company answers 404 like a missing
one. The owner-or-admin check is ``require_company_admin``, applied by ``ProjectTeamService`` to every write.
"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from typing import AsyncIterator, List, Literal, Optional

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from api.user_management.dependencies import get_current_user, require_org_context
from autobot_shared.http_refusal import http_refusal
from autobot_shared.singleton_factory import lazy_singleton
from llc.deps import SESSION_DEP, load_owned_project
from user_management.services import TenantContext

from ..models.project_team import LLCProjectMember
from ..services.authz import NotAuthorisedError
from ..services.company_os.errors import CompanyOsError, CompanyOsNotFound
from ..services.project_team import ProjectTeamService
from ..services.reporting_line import Holder
from ._common import actor_id, forbidden

router = APIRouter(tags=["llc-project-team"])

_get_teams = lazy_singleton(ProjectTeamService)


class ProjectHolder(BaseModel):
    """A person or an agent."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    type: Literal["user", "agent"]
    id: uuid.UUID


class DesignationWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Required, and null to clear the position.
    holder: Optional[ProjectHolder]


class ProjectMemberCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    holder: ProjectHolder


class ProjectMemberResponse(BaseModel):
    id: uuid.UUID
    holder: ProjectHolder
    added_by_user_id: Optional[uuid.UUID]
    created_at: datetime


class ProjectTeamResponse(BaseModel):
    project_id: uuid.UUID
    manager: Optional[ProjectHolder]
    lead: Optional[ProjectHolder]
    members: List[ProjectMemberResponse]
    #: False for an ended project, which adds no reporting line.
    live: bool


def _holder(body: Optional[ProjectHolder]) -> Optional[Holder]:
    return None if body is None else Holder(type=body.type, id=body.id)


def _member(row: LLCProjectMember) -> ProjectMemberResponse:
    return ProjectMemberResponse(
        id=row.id,
        holder=ProjectHolder(type=row.holder_type, id=row.holder_id),
        added_by_user_id=row.added_by_user_id,
        created_at=row.created_at,
    )


@asynccontextmanager
async def team_refusals() -> AsyncIterator[None]:
    """The service's refusals as 403, 404 and 422."""
    try:
        yield
    except NotAuthorisedError as exc:
        raise forbidden(exc) from exc
    except CompanyOsNotFound as exc:
        raise http_refusal(status.HTTP_404_NOT_FOUND, exc, scope="project_team.not_found") from exc
    except CompanyOsError as exc:
        raise http_refusal(status.HTTP_422_UNPROCESSABLE_CONTENT, exc, scope="project_team.invalid") from exc


@router.get("/projects/{project_id}/team", response_model=ProjectTeamResponse)
async def get_project_team(
    project_id: uuid.UUID,
    session: AsyncSession = SESSION_DEP,
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> ProjectTeamResponse:
    project = await load_owned_project(project_id, session, ctx)
    async with team_refusals():
        team = await _get_teams().team(session, project.company_id, project_id)
    return ProjectTeamResponse(
        project_id=project_id,
        manager=None if team.manager is None else ProjectHolder.model_validate(team.manager),
        lead=None if team.lead is None else ProjectHolder.model_validate(team.lead),
        members=[_member(row) for row in team.members],
        live=team.live,
    )


@router.put("/projects/{project_id}/team/manager", status_code=status.HTTP_204_NO_CONTENT)
async def set_project_manager(
    project_id: uuid.UUID,
    body: DesignationWrite,
    session: AsyncSession = SESSION_DEP,
    current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> None:
    """Owner or admin of the company (``require_company_admin``)."""
    project = await load_owned_project(project_id, session, ctx)
    async with team_refusals():
        await _get_teams().set_manager(
            session, project.company_id, project_id, _holder(body.holder), actor_user_id=actor_id(current_user)
        )
    await session.commit()


@router.put("/projects/{project_id}/team/lead", status_code=status.HTTP_204_NO_CONTENT)
async def set_project_lead(
    project_id: uuid.UUID,
    body: DesignationWrite,
    session: AsyncSession = SESSION_DEP,
    current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> None:
    """Owner or admin of the company (``require_company_admin``)."""
    project = await load_owned_project(project_id, session, ctx)
    async with team_refusals():
        await _get_teams().set_lead(
            session, project.company_id, project_id, _holder(body.holder), actor_user_id=actor_id(current_user)
        )
    await session.commit()


@router.post(
    "/projects/{project_id}/team/members",
    response_model=ProjectMemberResponse,
    status_code=status.HTTP_201_CREATED,
)
async def add_project_member(
    project_id: uuid.UUID,
    body: ProjectMemberCreate,
    session: AsyncSession = SESSION_DEP,
    current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> ProjectMemberResponse:
    """Owner or admin of the company (``require_company_admin``). Adding a member twice changes nothing."""
    project = await load_owned_project(project_id, session, ctx)
    async with team_refusals():
        row = await _get_teams().add_member(
            session, project.company_id, project_id, _holder(body.holder), actor_user_id=actor_id(current_user)
        )
    response = _member(row)
    await session.commit()
    return response


@router.delete("/projects/{project_id}/team/members/{member_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_project_member(
    project_id: uuid.UUID,
    member_id: uuid.UUID,
    session: AsyncSession = SESSION_DEP,
    current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> None:
    """Owner or admin of the company (``require_company_admin``)."""
    project = await load_owned_project(project_id, session, ctx)
    async with team_refusals():
        await _get_teams().remove_member(
            session, project.company_id, project_id, member_id, actor_user_id=actor_id(current_user)
        )
    await session.commit()
