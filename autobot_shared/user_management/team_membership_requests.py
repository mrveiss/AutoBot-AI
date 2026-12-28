# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Team errors, and how a membership is read, locked, checked and built (#620, #24093).

Split out of ``team_service`` so that file does not grow past its size ceiling (#19630); the
errors are re-exported from ``team_service``, where callers import them."""

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.time_utils import now_utc
from autobot_shared.user_management.models.team import Team, TeamMembership


class TeamServiceError(Exception):
    """Base exception for team service errors."""


class TeamNotFoundError(TeamServiceError):
    """Raised when team is not found."""


class DuplicateTeamError(TeamServiceError):
    """Raised when attempting to create a duplicate team."""


class MembershipError(TeamServiceError):
    """Raised for membership-related errors."""


class PersonNotFoundError(TeamServiceError):
    """Raised for a person who does not exist, or does not belong to the team's organization (#24089)."""


class TeamMembershipRequestMixin:
    """Mixed into ``TeamService``: needs ``VALID_ROLES`` and ``get_team``."""

    VALID_ROLES: set[str]
    session: AsyncSession

    if TYPE_CHECKING:

        async def get_team(self, team_id: uuid.UUID) -> Team | None: ...

    async def _lock_team(self, team_id: uuid.UUID) -> None:
        """Hold the team's row until the commit: one request at a time counts its owners (#24093).

        Two requests that each take one of the last two owners away would both count two without it. The team
        and not its memberships, because those that are added while a request waits would not be held. The full
        ``FOR UPDATE`` makes an insert of a membership wait too: its foreign key asks for the same row.
        """
        await self.session.execute(select(Team.id).where(Team.id == team_id).with_for_update())

    async def _get_membership(
        self, team_id: uuid.UUID, user_id: uuid.UUID, *, to_change: bool = False
    ) -> TeamMembership | None:
        """The membership record. *to_change*: with the team locked, and as it is stored by then."""
        query = select(TeamMembership).where(TeamMembership.team_id == team_id, TeamMembership.user_id == user_id)
        if to_change:
            await self._lock_team(team_id)
            # The session may hold the record as it was read before the lock.
            query = query.execution_options(populate_existing=True)
        return (await self.session.execute(query)).scalar_one_or_none()

    async def _validate_membership_request(
        self,
        team_id: uuid.UUID,
        user_id: uuid.UUID,
        role: str,
    ) -> Team:
        """
        Validate a membership request before adding a member.

        Checks role validity, team existence, and existing membership. Issue #620.

        Args:
            team_id: Team ID
            user_id: User ID to add
            role: Requested role

        Returns:
            Team instance if validation passes

        Raises:
            MembershipError: If role invalid or user already a member
            TeamNotFoundError: If team not found
        """
        if role not in self.VALID_ROLES:
            raise MembershipError(f"Invalid role '{role}'. Must be one of: {self.VALID_ROLES}")

        team = await self.get_team(team_id)
        if not team:
            raise TeamNotFoundError(f"Team {team_id} not found")

        existing = await self._get_membership(team_id, user_id)
        if existing:
            raise MembershipError(f"User {user_id} is already a member of team {team_id}")

        return team

    async def _require_person_of(self, team: Team, user_id: uuid.UUID) -> None:
        """Refuse a person of another organization with the same error as an unknown one (#24089).

        A person belongs to the organization that their account names (``User.org_id``). Company OS
        counts the members of the company instead: its route checks them itself and passes
        ``person_checked``, because this shared service knows nothing of company memberships.
        """
        user_model = inspect(TeamMembership).relationships["user"].mapper.class_  # each backend has its own
        person = await self.session.get(user_model, user_id)
        if person is None or person.deleted_at is not None or person.org_id != team.org_id:
            raise PersonNotFoundError(f"User {user_id} not found in the organization of team {team.id}")

    async def _insert_membership(self, team_id: uuid.UUID, user_id: uuid.UUID, role: str) -> TeamMembership:
        """Store a new membership; losing a race against the same one is refused like a duplicate (#24089)."""
        membership = self._create_membership_instance(team_id, user_id, role)
        self.session.add(membership)
        try:
            await self.session.flush()
        except IntegrityError as exc:
            raise MembershipError(f"User {user_id} could not be added to team {team_id}") from exc
        return membership

    async def _membership_in_live_team(self, team_id: uuid.UUID, user_id: uuid.UUID) -> tuple[Team, TeamMembership]:
        """The team and the membership to change, only while the team is live and in the caller's organization (#24089).

        That is asked before the lock, so a request for another organization's team holds nothing of it.
        """
        team = await self.get_team(team_id)
        if not team:
            raise TeamNotFoundError(f"Team {team_id} not found")
        membership = await self._get_membership(team_id, user_id, to_change=True)
        if not membership:
            raise MembershipError(f"User {user_id} is not a member of team {team_id}")
        return team, membership

    def _create_membership_instance(
        self,
        team_id: uuid.UUID,
        user_id: uuid.UUID,
        role: str,
    ) -> TeamMembership:
        """
        Create a new TeamMembership instance.

        Issue #620.

        Args:
            team_id: Team ID
            user_id: User ID
            role: Membership role

        Returns:
            New TeamMembership instance
        """
        return TeamMembership(
            id=uuid.uuid4(),
            team_id=team_id,
            user_id=user_id,
            role=role,
            joined_at=now_utc(),
        )
