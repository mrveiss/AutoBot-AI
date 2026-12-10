# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""AutoBot team delete and member removal answer a failed membership-epoch bump as 503 (#20443).

The REAL ``TeamService`` queues the bump; the route commits through ``commit_or_503`` so the failure is
answered while it still can be, instead of reaching only the log after the response. The change stands.
Only storage is stood in for: the session, the team and membership lookups, the audit write and the epoch
store (no live Redis is touched).
"""

import sys
import uuid
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from autobot_shared import membership_epoch
from autobot_shared.db_session import POST_COMMIT_CALLBACKS
from autobot_shared.user_management.revocation_outcome import (
    MEMBERSHIP_HARD_DELETE_INCOMPLETE_MESSAGE,
    MEMBERSHIP_REMOVAL_INCOMPLETE_MESSAGE,
)
from testkit.fake_async_session import FakeAsyncSession

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _real_orm_import import import_modules_with_real_orm  # noqa: E402

autobot_teams, team_service_module = import_modules_with_real_orm(
    ("api.autobot_teams", "autobot_shared.user_management.team_service")
)
TeamService = team_service_module.TeamService

_ORG = uuid.uuid4()
_TEAM_ID = uuid.uuid4()
_USER_ID = uuid.uuid4()


@pytest.fixture
def bumps(monkeypatch):
    """The membership-epoch store: records bumps, fails them while ``down``."""
    state = SimpleNamespace(bumped=[], down=True)

    async def bump_once(org_id):
        if state.down:
            raise membership_epoch.MembershipEpochBumpError("no Redis client")
        state.bumped.append(org_id)
        return "token"

    monkeypatch.setattr(membership_epoch, "MEMBERSHIP_EPOCH_BUMP_BACKOFF_SECONDS", 0.0)
    monkeypatch.setattr(membership_epoch, "_bump_once", bump_once)
    return state


@pytest.fixture
def world(monkeypatch):
    """A team of ``_ORG`` and a (non-owner) membership, served by the real service's lookups."""
    team = SimpleNamespace(id=_TEAM_ID, org_id=_ORG, name="Ops", deleted_at=None)
    membership = SimpleNamespace(role="member")
    monkeypatch.setattr(autobot_teams, "TeamService", TeamService)
    monkeypatch.setattr(TeamService, "get_team", AsyncMock(return_value=team))
    monkeypatch.setattr(TeamService, "_get_membership", AsyncMock(return_value=membership))
    monkeypatch.setattr(TeamService, "_audit_log", AsyncMock())
    monkeypatch.setattr(team_service_module, "now_utc", lambda: datetime(2026, 1, 1))
    session = FakeAsyncSession()
    session.info[POST_COMMIT_CALLBACKS] = []  # what async_session_scope seeds
    session.delete = AsyncMock()
    return SimpleNamespace(session=session, team=team, membership=membership)


@pytest.mark.asyncio
async def test_team_delete_answers_503_not_to_repeat_when_the_bump_fails_and_the_delete_stands(world, bumps):
    with pytest.raises(HTTPException) as raised:
        await autobot_teams.delete_team(_TEAM_ID, {}, world.session)
    assert raised.value.status_code == 503 and raised.value.detail == MEMBERSHIP_HARD_DELETE_INCOMPLETE_MESSAGE
    assert world.team.deleted_at is not None, "the soft delete stands"
    assert world.session.commits == 1 and world.session.rollbacks == 0


@pytest.mark.asyncio
async def test_team_delete_success_bumps_the_organisation_once(world, bumps):
    bumps.down = False
    assert await autobot_teams.delete_team(_TEAM_ID, {}, world.session) is None
    assert bumps.bumped == [_ORG] and world.session.commits == 1


@pytest.mark.asyncio
async def test_member_removal_answers_503_not_to_repeat_when_the_bump_fails_and_the_removal_stands(world, bumps):
    with pytest.raises(HTTPException) as raised:
        await autobot_teams.remove_team_member(_TEAM_ID, _USER_ID, {}, world.session)
    assert raised.value.status_code == 503 and raised.value.detail == MEMBERSHIP_REMOVAL_INCOMPLETE_MESSAGE
    world.session.delete.assert_awaited_once_with(world.membership)
    assert world.session.commits == 1 and world.session.rollbacks == 0


@pytest.mark.asyncio
async def test_member_removal_success_bumps_the_organisation_once(world, bumps):
    bumps.down = False
    assert await autobot_teams.remove_team_member(_TEAM_ID, _USER_ID, {}, world.session) is None
    assert bumps.bumped == [_ORG] and world.session.commits == 1


@pytest.mark.asyncio
async def test_a_missing_team_is_still_the_404_and_commits_nothing(world, bumps, monkeypatch):
    monkeypatch.setattr(TeamService, "get_team", AsyncMock(return_value=None))
    with pytest.raises(HTTPException) as raised:
        await autobot_teams.delete_team(_TEAM_ID, {}, world.session)
    assert raised.value.status_code == 404
    assert world.session.commits == 0
