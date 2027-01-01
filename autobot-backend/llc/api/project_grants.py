# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A project's capability grants (#15767).

Routes:
  GET    /projects/{project_id}/grants             — any user of the project's company
  POST   /projects/{project_id}/grants             — company owner or admin
  DELETE /projects/{project_id}/grants/{grant_id}  — company owner or admin

The owner-or-admin check is ``require_company_admin``, applied by ``ProjectGrantService`` to every write, so
creating a project gives no right to grant on it. A project of another company answers 404 like a missing one.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from api.user_management.dependencies import get_current_user, require_org_context
from autobot_shared.singleton_factory import lazy_singleton
from llc.deps import SESSION_DEP, load_owned_project
from user_management.services import TenantContext

from ..services.project_scope import ProjectGrantService
from ..services.reporting_line import Holder
from ._common import actor_id
from .project_team import ProjectHolder, team_refusals

router = APIRouter(tags=["llc-project-grants"])

_get_grants = lazy_singleton(ProjectGrantService)


class ProjectGrantCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    holder: ProjectHolder
    capability: str


class ProjectGrantResponse(BaseModel):
    id: uuid.UUID
    holder: ProjectHolder
    capability: str
    granted_by_user_id: Optional[uuid.UUID]
    created_at: datetime


def _grant(row: object) -> ProjectGrantResponse:
    return ProjectGrantResponse(
        id=row.id,
        holder=ProjectHolder(type=row.holder_type, id=row.holder_id),
        capability=row.capability,
        granted_by_user_id=row.granted_by_user_id,
        created_at=row.created_at,
    )


@router.get("/projects/{project_id}/grants", response_model=List[ProjectGrantResponse])
async def list_project_grants(
    project_id: uuid.UUID,
    session: AsyncSession = SESSION_DEP,
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> List[ProjectGrantResponse]:
    project = await load_owned_project(project_id, session, ctx)
    return [_grant(row) for row in await _get_grants().list_active(session, project.company_id, project_id)]


@router.post("/projects/{project_id}/grants", response_model=ProjectGrantResponse, status_code=status.HTTP_201_CREATED)
async def issue_project_grant(
    project_id: uuid.UUID,
    body: ProjectGrantCreate,
    session: AsyncSession = SESSION_DEP,
    current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> ProjectGrantResponse:
    """Owner or admin of the company (``require_company_admin``)."""
    project = await load_owned_project(project_id, session, ctx)
    async with team_refusals():
        row = await _get_grants().issue(
            session,
            project.company_id,
            project_id,
            Holder(type=body.holder.type, id=body.holder.id),
            body.capability,
            actor_user_id=actor_id(current_user),
        )
    response = _grant(row)
    await session.commit()
    return response


@router.delete("/projects/{project_id}/grants/{grant_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_project_grant(
    project_id: uuid.UUID,
    grant_id: uuid.UUID,
    session: AsyncSession = SESSION_DEP,
    current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> None:
    """Owner or admin of the company (``require_company_admin``)."""
    project = await load_owned_project(project_id, session, ctx)
    async with team_refusals():
        await _get_grants().revoke(
            session, project.company_id, project_id, grant_id, actor_user_id=actor_id(current_user)
        )
    await session.commit()
