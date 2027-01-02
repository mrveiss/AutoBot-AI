# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
AutoBot Team Management API

Manages teams in the remote AutoBot database (AUTOBOT_POSTGRES_HOST:5432/autobot_users).
Teams group application users for collaboration and shared resources.
"""

import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.auth.permissions import Permission
from autobot_shared.http_refusal import fixed_refusal
from autobot_shared.user_management.revocation_outcome import (
    MEMBERSHIP_NOT_REPEATABLE_MESSAGE,
    MEMBERSHIP_REMOVAL_INCOMPLETE_MESSAGE,
    commit_or_503,
)
from services.auth import require_permission
from user_management.database import get_autobot_db, reraise_database_fault
from user_management.services import TeamService, TenantContext

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/autobot-teams", tags=["autobot-teams"])


# Pydantic schemas for teams
class AutobotTeamCreate(BaseModel):
    """Schema for creating a team."""

    name: str = Field(..., min_length=1, max_length=100)
    description: str | None = None
    organization_id: uuid.UUID | None = None


class AutobotTeamUpdate(BaseModel):
    """Schema for updating a team."""

    name: str | None = Field(None, min_length=1, max_length=100)
    description: str | None = None


class AutobotTeamResponse(BaseModel):
    """Schema for team response."""

    id: uuid.UUID
    name: str
    description: str | None
    organization_id: uuid.UUID | None
    created_at: str
    updated_at: str

    model_config = ConfigDict(from_attributes=True)


class AutobotTeamListResponse(BaseModel):
    """Schema for paginated team list response."""

    teams: list[AutobotTeamResponse]
    total: int
    limit: int
    offset: int


class TeamMemberAdd(BaseModel):
    """Schema for adding a member to a team."""

    user_id: uuid.UUID
    role: str = "member"


@router.post("", response_model=AutobotTeamResponse, status_code=status.HTTP_201_CREATED)
async def create_team(
    team_data: AutobotTeamCreate,
    current_user: dict = Depends(require_permission(Permission.ADMIN_USERS_WRITE)),
    db: AsyncSession = Depends(get_autobot_db),
) -> AutobotTeamResponse:
    """Create a new AutoBot team."""
    logger.info("Creating AutoBot team: %s", team_data.name)
    context = TenantContext(is_platform_admin=True)
    team_service = TeamService(db, context)

    try:
        team = await team_service.create_team(
            name=team_data.name,
            description=team_data.description,
            organization_id=team_data.organization_id,
        )
        return AutobotTeamResponse.model_validate(team)
    except Exception as e:
        reraise_database_fault(e)
        logger.error("Failed to create AutoBot team: %s", e)
        raise fixed_refusal(status.HTTP_400_BAD_REQUEST) from e


@router.get("", response_model=AutobotTeamListResponse)
async def list_teams(
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=1000),
    search: str = Query(None),
    current_user: dict = Depends(require_permission(Permission.ADMIN_USERS_WRITE)),
    db: AsyncSession = Depends(get_autobot_db),
) -> AutobotTeamListResponse:
    """List AutoBot teams with pagination and search."""
    logger.info("Listing AutoBot teams (skip=%d, limit=%d, search=%s)", skip, limit, search)
    context = TenantContext(is_platform_admin=True)
    team_service = TeamService(db, context)

    teams, total = await team_service.list_teams(limit=limit, offset=skip, search=search)
    return AutobotTeamListResponse(
        teams=[AutobotTeamResponse.model_validate(team) for team in teams],
        total=total,
        limit=limit,
        offset=skip,
    )


@router.get("/{team_id}", response_model=AutobotTeamResponse)
async def get_team(
    team_id: uuid.UUID,
    current_user: dict = Depends(require_permission(Permission.ADMIN_USERS_WRITE)),
    db: AsyncSession = Depends(get_autobot_db),
) -> AutobotTeamResponse:
    """Get AutoBot team by ID."""
    context = TenantContext(is_platform_admin=True)
    team_service = TeamService(db, context)

    team = await team_service.get_team(team_id)
    if not team:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Team not found")
    return AutobotTeamResponse.model_validate(team)


@router.patch("/{team_id}", response_model=AutobotTeamResponse)
async def update_team(
    team_id: uuid.UUID,
    updates: AutobotTeamUpdate,
    current_user: dict = Depends(require_permission(Permission.ADMIN_USERS_WRITE)),
    db: AsyncSession = Depends(get_autobot_db),
) -> AutobotTeamResponse:
    """Update AutoBot team."""
    logger.info("Updating AutoBot team: %s", team_id)
    context = TenantContext(is_platform_admin=True)
    team_service = TeamService(db, context)

    try:
        team = await team_service.update_team(
            team_id=team_id,
            name=updates.name,
            description=updates.description,
        )
        return AutobotTeamResponse.model_validate(team)
    except Exception as e:
        reraise_database_fault(e)
        logger.error("Failed to update AutoBot team: %s", e)
        raise fixed_refusal(status.HTTP_404_NOT_FOUND) from e


@router.delete("/{team_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_team(
    team_id: uuid.UUID,
    current_user: dict = Depends(require_permission(Permission.ADMIN_USERS_WRITE)),
    db: AsyncSession = Depends(get_autobot_db),
) -> None:
    """Delete AutoBot team."""
    logger.info("Deleting AutoBot team: %s", team_id)
    context = TenantContext(is_platform_admin=True)
    team_service = TeamService(db, context)

    try:
        await team_service.delete_team(team_id)
    except Exception as e:
        reraise_database_fault(e)
        logger.error("Failed to delete AutoBot team: %s", e)
        raise fixed_refusal(status.HTTP_404_NOT_FOUND) from e

    # A soft-deleted team is no longer found, so a repeat answers 404 and cannot re-queue the bump (#20443).
    await commit_or_503(db, membership_message=MEMBERSHIP_NOT_REPEATABLE_MESSAGE)


@router.post("/{team_id}/members", status_code=status.HTTP_201_CREATED)
async def add_team_member(
    team_id: uuid.UUID,
    member: TeamMemberAdd,
    current_user: dict = Depends(require_permission(Permission.ADMIN_USERS_WRITE)),
    db: AsyncSession = Depends(get_autobot_db),
) -> dict:
    """Add a member to an AutoBot team."""
    logger.info("Adding member %s to team %s", member.user_id, team_id)
    context = TenantContext(is_platform_admin=True)
    team_service = TeamService(db, context)

    try:
        await team_service.add_member(
            team_id=team_id,
            user_id=member.user_id,
            role=member.role,
        )
        return {"message": "Member added successfully"}
    except Exception as e:
        reraise_database_fault(e)
        logger.error("Failed to add team member: %s", e)
        raise fixed_refusal(status.HTTP_400_BAD_REQUEST) from e


@router.delete("/{team_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_team_member(
    team_id: uuid.UUID,
    user_id: uuid.UUID,
    current_user: dict = Depends(require_permission(Permission.ADMIN_USERS_WRITE)),
    db: AsyncSession = Depends(get_autobot_db),
) -> None:
    """Remove a member from an AutoBot team."""
    logger.info("Removing member %s from team %s", user_id, team_id)
    context = TenantContext(is_platform_admin=True)
    team_service = TeamService(db, context)

    try:
        await team_service.remove_member(team_id=team_id, user_id=user_id)
    except Exception as e:
        reraise_database_fault(e)
        logger.error("Failed to remove team member: %s", e)
        raise fixed_refusal(status.HTTP_404_NOT_FOUND) from e

    # The membership row is gone, so a repeat answers 404 and cannot re-queue the bump (#20443).
    await commit_or_503(db, membership_message=MEMBERSHIP_REMOVAL_INCOMPLETE_MESSAGE)
