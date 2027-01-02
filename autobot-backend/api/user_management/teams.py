# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Teams API Endpoints

REST API for team management operations.

Every route but ``/my-teams`` is admin-only (#16276, owner ruling 2026-09-11),
matching the SLM backend's ``ADMIN_USERS_WRITE`` gate on its equivalent
``/api/autobot-teams`` routes. They used to check no role at all -- and
``TeamService`` checks none either -- so any logged-in org member could
create, rename and delete teams and change their membership.
``/my-teams`` stays login-only: it returns only the caller's own teams.
"""

import uuid
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Query, status

from api.schemas_agent import (
    MemberAddedResponse,
    MemberRemovedResponse,
    MemberResponse,
    MembershipUpdate,
    TeamCreate,
    TeamCreatedResponse,
    TeamDeletedResponse,
    TeamListResponse,
    TeamResponse,
    TeamUpdate,
)
from api.user_management.dependencies import (
    get_team_service,
    require_org_context,
    require_platform_admin,
    user_management_route_marker,
)
from autobot_shared.http_refusal import fixed_refusal
from autobot_shared.logging_manager import get_logger
from autobot_shared.models.pagination import PaginationParams
from autobot_shared.user_management.revocation_outcome import (
    MEMBERSHIP_NOT_REPEATABLE_MESSAGE,
    MEMBERSHIP_REMOVAL_INCOMPLETE_MESSAGE,
    commit_or_503,
)
from autobot_shared.user_management.team_membership_requests import PersonNotFoundError
from user_management.services import TeamService, TenantContext
from user_management.services.team_service import (
    DuplicateTeamError,
    MembershipError,
    TeamNotFoundError,
)

router = APIRouter(prefix="/teams", tags=["Teams"])
logger = get_logger(__name__)


# -------------------------------------------------------------------------
# Team CRUD Endpoints
# -------------------------------------------------------------------------


@router.get(
    "",
    response_model=TeamListResponse,
    summary="List teams",
    description="List teams in the current organization.",
    dependencies=[
        Depends(user_management_route_marker),
        Depends(require_platform_admin),  # before org context: no session for a refusal (#15805)
        Depends(require_org_context),
    ],
)
async def list_teams(
    pagination: PaginationParams = Depends(),
    search: str | None = Query(None, description="Search by name or description"),
    team_service: TeamService = Depends(get_team_service),
):
    """List teams with pagination."""
    teams, total = await team_service.list_teams(
        limit=pagination.limit,
        offset=pagination.offset,
        search=search,
    )

    return TeamListResponse(
        teams=[_team_to_response(team) for team in teams],
        total=total,
        limit=pagination.limit,
        offset=pagination.offset,
    )


@router.post(
    "",
    response_model=TeamCreatedResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create team",
    description="Create a new team in the current organization.",
    dependencies=[
        Depends(user_management_route_marker),
        Depends(require_platform_admin),  # before org context: no session for a refusal (#15805)
        Depends(require_org_context),
    ],
)
async def create_team(
    team_data: TeamCreate,
    team_service: TeamService = Depends(get_team_service),
):
    """Create a new team."""
    try:
        team = await team_service.create_team(
            name=team_data.name,
            description=team_data.description,
            settings=team_data.settings,
            is_default=team_data.is_default,
        )

        return TeamCreatedResponse(
            message=f"Team '{team.name}' created successfully",
            team=_team_to_response(team),
        )

    except DuplicateTeamError:
        raise fixed_refusal(status.HTTP_409_CONFLICT)


# -------------------------------------------------------------------------
# User's Teams Endpoint
# -------------------------------------------------------------------------
# #16277: declared BEFORE ``/{team_id}``. Starlette routes to the first path
# that matches, and ``{team_id}`` matches the segment ``my-teams`` too; it then
# failed UUID parsing with a 422, so ``get_my_teams`` could never run.
# ``teams_route_order_test.py`` pins the order.


@router.get(
    "/my-teams",
    response_model=List[TeamResponse],
    summary="Get my teams",
    description="Get all teams the current user is a member of.",
    # Login-only by design: it returns the caller's OWN memberships (#16276).
    dependencies=[Depends(user_management_route_marker)],
)
async def get_my_teams(
    context: TenantContext = Depends(require_org_context),
    team_service: TeamService = Depends(get_team_service),
):
    """Get teams for current user."""
    if not context.user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User ID not found in context",
        )

    teams = await team_service.get_user_teams(context.user_id, with_memberships=True)
    return [_team_to_response(team) for team in teams]


@router.get(
    "/{team_id}",
    response_model=TeamResponse,
    summary="Get team",
    description="Get a specific team by ID.",
    dependencies=[
        Depends(user_management_route_marker),
        Depends(require_platform_admin),
    ],
)
async def get_team(
    team_id: uuid.UUID,
    team_service: TeamService = Depends(get_team_service),
):
    """Get team by ID."""
    team = await team_service.get_team(team_id)
    if not team:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Team {team_id} not found",
        )

    return _team_to_response(team)


@router.patch(
    "/{team_id}",
    response_model=TeamResponse,
    summary="Update team",
    description="Update a team's details.",
    dependencies=[
        Depends(user_management_route_marker),
        Depends(require_platform_admin),
    ],
)
async def update_team(
    team_id: uuid.UUID,
    team_data: TeamUpdate,
    team_service: TeamService = Depends(get_team_service),
):
    """Update team details."""
    try:
        team = await team_service.update_team(
            team_id=team_id,
            name=team_data.name,
            description=team_data.description,
            settings=team_data.settings,
        )

        return _team_to_response(team)

    except TeamNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Team {team_id} not found",
        )
    except DuplicateTeamError:
        raise fixed_refusal(status.HTTP_409_CONFLICT)


@router.delete(
    "/{team_id}",
    response_model=TeamDeletedResponse,
    summary="Delete team",
    description="Delete a team (soft delete by default).",
    dependencies=[
        Depends(user_management_route_marker),
        Depends(require_platform_admin),
    ],
)
async def delete_team(
    team_id: uuid.UUID,
    hard_delete: bool = Query(False, description="Permanently delete team"),
    team_service: TeamService = Depends(get_team_service),
):
    """Delete team."""
    try:
        await team_service.delete_team(team_id, hard_delete=hard_delete)
        # A soft-deleted team is no longer found, so neither kind of delete can be repeated (#20443).
        await commit_or_503(team_service.session, membership_message=MEMBERSHIP_NOT_REPEATABLE_MESSAGE)
        return TeamDeletedResponse(
            message=f"Team {team_id} deleted successfully",
        )

    except TeamNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Team {team_id} not found",
        )


# -------------------------------------------------------------------------
# Membership Endpoints
# -------------------------------------------------------------------------


@router.get(
    "/{team_id}/members",
    response_model=List[MemberResponse],
    summary="List team members",
    description="List all members of a team.",
    dependencies=[
        Depends(user_management_route_marker),
        Depends(require_platform_admin),
    ],
)
async def list_team_members(
    team_id: uuid.UUID,
    role: str | None = Query(None, description="Filter by role"),
    team_service: TeamService = Depends(get_team_service),
):
    """List team members."""
    memberships = await team_service.get_team_members(team_id, role=role)
    return [_membership_to_response(m) for m in memberships]


@router.post(
    "/{team_id}/members/{user_id}",
    response_model=MemberAddedResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Add team member",
    description="Add a user to a team.",
    dependencies=[
        Depends(user_management_route_marker),
        Depends(require_platform_admin),
    ],
)
async def add_team_member(
    team_id: uuid.UUID,
    user_id: uuid.UUID,
    role: str = Query("member", description="Member role (owner, admin, member)"),
    team_service: TeamService = Depends(get_team_service),
):
    """Add user to team."""
    try:
        membership = await team_service.add_member(team_id, user_id, role=role)
        return MemberAddedResponse(
            message=f"User added to team with role '{role}'",
            member=_membership_to_response(membership),
        )

    except TeamNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Team {team_id} not found",
        )
    except PersonNotFoundError:
        raise fixed_refusal(status.HTTP_404_NOT_FOUND)
    except MembershipError:
        raise fixed_refusal(status.HTTP_409_CONFLICT)


@router.delete(
    "/{team_id}/members/{user_id}",
    response_model=MemberRemovedResponse,
    summary="Remove team member",
    description="Remove a user from a team.",
    dependencies=[
        Depends(user_management_route_marker),
        Depends(require_platform_admin),
    ],
)
async def remove_team_member(
    team_id: uuid.UUID,
    user_id: uuid.UUID,
    team_service: TeamService = Depends(get_team_service),
):
    """Remove user from team."""
    try:
        await team_service.remove_member(team_id, user_id)
        # The membership row is gone, so a repeat answers 400 and cannot re-queue the bump (#20443).
        await commit_or_503(team_service.session, membership_message=MEMBERSHIP_REMOVAL_INCOMPLETE_MESSAGE)
        return MemberRemovedResponse(
            message="Member removed from team",
        )

    except TeamNotFoundError:
        raise fixed_refusal(status.HTTP_404_NOT_FOUND)
    except MembershipError:
        raise fixed_refusal(status.HTTP_400_BAD_REQUEST)


@router.patch(
    "/{team_id}/members/{user_id}",
    response_model=MemberResponse,
    summary="Update member role",
    description="Change a team member's role.",
    dependencies=[
        Depends(user_management_route_marker),
        Depends(require_platform_admin),
    ],
)
async def update_member_role(
    team_id: uuid.UUID,
    user_id: uuid.UUID,
    update_data: MembershipUpdate,
    team_service: TeamService = Depends(get_team_service),
):
    """Update member role."""
    try:
        membership = await team_service.change_member_role(team_id, user_id, update_data.role)
        return _membership_to_response(membership)

    except TeamNotFoundError:
        raise fixed_refusal(status.HTTP_404_NOT_FOUND)
    except MembershipError:
        raise fixed_refusal(status.HTTP_400_BAD_REQUEST)


# -------------------------------------------------------------------------
# Helper Functions
# -------------------------------------------------------------------------


def _team_to_response(team) -> TeamResponse:
    """Convert Team model to TeamResponse schema."""
    member_count = len(team.memberships) if hasattr(team, "memberships") and team.memberships else 0

    return TeamResponse(
        id=team.id,
        org_id=team.org_id,
        name=team.name,
        description=team.description,
        settings=team.settings or {},
        is_default=team.is_default,
        member_count=member_count,
        created_at=team.created_at.isoformat() if team.created_at else "",
        updated_at=team.updated_at.isoformat() if team.updated_at else "",
    )


def _membership_to_response(membership) -> MemberResponse:
    """Convert TeamMembership model to MemberResponse schema."""
    user = membership.user if hasattr(membership, "user") else None

    return MemberResponse(
        user_id=membership.user_id,
        username=user.username if user else "unknown",
        email=user.email if user else "unknown",
        display_name=user.display_name if user else None,
        role=membership.role,
        joined_at=membership.joined_at.isoformat() if membership.joined_at else "",
    )
