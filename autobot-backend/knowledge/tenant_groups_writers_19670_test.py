# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A hard user or organisation delete reaches every worker's cached team memberships (#19670).

Deactivating or soft-deleting a user or an organisation does the same, and the team lookup itself hides
a user or organisation in that state (#20443, closing the membership-cache rows of #19670).

The membership rows go with a database-level cascade, never through ``TeamService``, so the
delete services queue the per-organisation membership-epoch bump themselves, after the commit.
The cache, epoch store and read are the real ones (``tenant_group_ids``); only the Redis client and
the SQL are faked, and the "table" the team lookup reads is changed by the delete itself.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from cachetools import TTLCache
from sqlalchemy import select

from autobot_shared import membership_epoch
from autobot_shared.db_session import POST_COMMIT_CALLBACKS, PostCommitCallbackError, _run_post_commit_callbacks
from autobot_shared.user_management.base_service import TenantContext
from autobot_shared.user_management.organization_service import OrganizationService
from autobot_shared.user_management.user_service import UserService
from knowledge import tenant_groups

TEAM_T = uuid.UUID("77777777-7777-7777-7777-777777777777")
USER_U = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
ORG_1 = uuid.UUID("11111111-1111-1111-1111-111111111111")
ORG_2 = uuid.UUID("22222222-2222-2222-2222-222222222222")
_GET_USER_TEAMS = "autobot_shared.user_management.team_service.TeamService.get_user_teams"


class _FakeRedis:
    def __init__(self) -> None:
        self.tokens: dict[str, str] = {}
        self.fail_set = 0

    async def set(self, key, value, nx=False):
        if self.fail_set:
            self.fail_set -= 1
            raise ConnectionError("redis down")
        if nx and key in self.tokens:
            return None
        self.tokens[key] = value
        return True

    async def get(self, key):
        return self.tokens[key].encode() if key in self.tokens else None


class _UserSvc(UserService):
    user_model = MagicMock()

    async def _guard_last_admin(self, *args, **kwargs):  # about the revocation marker; the guard has its own (#21018)
        return None


class _OrgSvc(OrganizationService):
    organization_model = MagicMock()
    user_model = MagicMock()


@pytest.fixture
def redis_db():
    db = _FakeRedis()
    with (
        patch.object(membership_epoch, "get_async_redis_client", AsyncMock(return_value=db)),
        patch.object(membership_epoch, "MEMBERSHIP_EPOCH_BUMP_BACKOFF_SECONDS", 0.0),
        # #20443: a delete also revokes the tokens; that store is not this test's subject.
        patch("autobot_shared.user_management.password_epoch.set_password_epoch", AsyncMock(return_value=1)),
        # #20443: so does an organisation delete, for its members, which this test's mock model cannot be queried for.
        patch(
            "autobot_shared.user_management.organization_service.queue_member_token_revocation",
            AsyncMock(return_value={}),
        ),
    ):
        yield db


def _session(table: dict, team_orgs=(ORG_1,)) -> MagicMock:
    """A session whose ``delete`` empties *table* (the cascade) and whose team-org query yields *team_orgs*.

    The organization has no user limit (#24104).
    """
    session = MagicMock()
    session.info = {POST_COMMIT_CALLBACKS: []}
    session.flush = AsyncMock()
    session.delete = AsyncMock(side_effect=lambda _row: table.clear())
    team_org_rows = MagicMock(all=lambda: list(team_orgs))
    session.execute = AsyncMock(return_value=MagicMock(scalars=lambda: team_org_rows, scalar_one_or_none=lambda: None))
    return session


async def _read(worker: TTLCache, table: dict) -> list[str]:
    """The removed user's KB group read on *worker*, over the live *table*."""
    teams = AsyncMock(side_effect=lambda uid: [SimpleNamespace(username="gone", id=t) for t in table.get("teams", [])])
    tenant = TenantContext(org_id=ORG_1, user_id=USER_U)
    with patch.object(tenant_groups, "_cache", worker), patch(_GET_USER_TEAMS, teams):
        return await tenant_groups.tenant_group_ids(tenant, MagicMock())


def _user_service(session) -> _UserSvc:
    svc = _UserSvc(session, TenantContext(org_id=ORG_1))
    svc.get_user = AsyncMock(
        return_value=SimpleNamespace(username="gone", id=USER_U, org_id=ORG_1, deleted_at=None, is_active=True)
    )
    svc._audit_log = AsyncMock()
    return svc


def _org_service(session) -> _OrgSvc:
    svc = _OrgSvc(session, TenantContext(org_id=ORG_1, is_platform_admin=True))
    svc.before_deletion = AsyncMock()  # what an installed package adds is tested with #24103
    svc.get_organization = AsyncMock(return_value=SimpleNamespace(username="gone", id=ORG_1, name="O", deleted_at=None))
    svc._audit_log = AsyncMock()
    return svc


@pytest.mark.asyncio
async def test_a_hard_deleted_user_loses_the_team_on_every_worker(redis_db):
    table = {"teams": [TEAM_T]}
    workers = [TTLCache(maxsize=16, ttl=3600), TTLCache(maxsize=16, ttl=3600)]
    for worker in workers:
        assert await _read(worker, table) == [str(TEAM_T)]
    session = _session(table)
    await _user_service(session).delete_user(USER_U, hard_delete=True)
    await _run_post_commit_callbacks(session)
    for worker in workers:
        assert await _read(worker, table) == []


@pytest.mark.asyncio
async def test_control_without_the_bump_the_cache_serves_the_deleted_user(redis_db):
    table = {"teams": [TEAM_T]}
    worker = TTLCache(maxsize=16, ttl=3600)
    await _read(worker, table)
    session = _session(table)
    await _user_service(session).delete_user(USER_U, hard_delete=True)  # committed, callbacks not run
    assert await _read(worker, table) == [str(TEAM_T)]


@pytest.mark.asyncio
async def test_the_user_delete_bumps_after_the_commit_for_each_organisation_it_held_a_team_in(redis_db):
    session = _session({}, team_orgs=(ORG_2,))
    await _user_service(session).delete_user(USER_U, hard_delete=True)
    assert redis_db.tokens == {}
    await _run_post_commit_callbacks(session)
    assert set(redis_db.tokens) == {membership_epoch.membership_epoch_key(o) for o in (ORG_1, ORG_2)}


@pytest.mark.asyncio
async def test_the_organisations_are_read_before_the_cascade_removes_the_rows(redis_db):
    order: list[str] = []
    session = _session({})
    session.execute = AsyncMock(
        side_effect=lambda *_: order.append("read") or MagicMock(scalars=lambda: MagicMock(all=lambda: []))
    )
    session.delete = AsyncMock(side_effect=lambda _row: order.append("delete"))
    await _user_service(session).delete_user(USER_U, hard_delete=True)
    assert order == ["read", "delete"]


@pytest.mark.asyncio
async def test_a_failed_bump_after_the_user_delete_is_raised_not_swallowed(redis_db):
    session = _session({})
    await _user_service(session).delete_user(USER_U, hard_delete=True)
    redis_db.fail_set = 99
    with pytest.raises(PostCommitCallbackError):
        await _run_post_commit_callbacks(session)


@pytest.mark.asyncio
async def test_a_hard_deleted_organisation_drops_its_cached_teams_on_every_worker(redis_db):
    table = {"teams": [TEAM_T]}
    workers = [TTLCache(maxsize=16, ttl=3600), TTLCache(maxsize=16, ttl=3600)]
    for worker in workers:
        await _read(worker, table)
    session = _session(table)
    await _org_service(session).delete_organization(ORG_1, hard_delete=True)
    await _run_post_commit_callbacks(session)
    for worker in workers:
        assert await _read(worker, table) == []
    assert set(redis_db.tokens) == {membership_epoch.membership_epoch_key(ORG_1)}


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["deactivate", "soft_delete"])
async def test_a_deactivated_or_soft_deleted_user_loses_the_team_on_every_worker(redis_db, change):
    """#20443: the rows stay, so only the bump and the hiding lookup take the team from a cached worker."""
    table = {"teams": [TEAM_T]}
    workers = [TTLCache(maxsize=16, ttl=3600), TTLCache(maxsize=16, ttl=3600)]
    for worker in workers:
        assert await _read(worker, table) == [str(TEAM_T)]
    session = _session(table, team_orgs=(ORG_2,))  # a team in another organisation, as for a hard delete
    service = _user_service(session)
    service.reassign_sessions = AsyncMock(return_value={})  # chat sessions are #20029's subject
    if change == "deactivate":
        await service.deactivate_user(USER_U)
    else:
        await service.delete_user(USER_U, hard_delete=False)
    table["teams"] = []  # what the lookup now answers for this user (see the query test below)
    await _run_post_commit_callbacks(session)
    for worker in workers:
        assert await _read(worker, table) == []
    assert set(redis_db.tokens) == {membership_epoch.membership_epoch_key(o) for o in (ORG_1, ORG_2)}


@pytest.mark.asyncio
async def test_a_reactivated_user_regains_the_team_on_every_worker(redis_db):
    """#20443: reactivation bumps the epoch too, so a worker that cached "no teams" resolves again."""
    table = {"teams": []}  # the lookup hides the inactive user
    workers = [TTLCache(maxsize=16, ttl=3600), TTLCache(maxsize=16, ttl=3600)]
    for worker in workers:
        assert await _read(worker, table) == []
    primed = dict(redis_db.tokens)  # the reads above mint the epoch token (SET NX)
    session = _session(table)
    service = _user_service(session)
    service.get_user.return_value.is_active = False
    await service.activate_user(USER_U)
    assert redis_db.tokens == primed, "nothing is written before the commit"
    table["teams"] = [TEAM_T]  # what the lookup now answers for the live user
    await _run_post_commit_callbacks(session)
    for worker in workers:
        assert await _read(worker, table) == [str(TEAM_T)]
    assert redis_db.tokens != primed, "the commit callbacks replaced the epoch token"
    assert set(redis_db.tokens) == {membership_epoch.membership_epoch_key(ORG_1)}


@pytest.mark.asyncio
async def test_a_soft_deleted_or_deactivated_organisation_drops_its_cached_teams_on_every_worker(redis_db):
    for change in ("deactivate", "soft_delete"):
        redis_db.tokens.clear()
        table = {"teams": [TEAM_T]}
        worker = TTLCache(maxsize=16, ttl=3600)
        await _read(worker, table)
        session = _session(table)
        service = _org_service(session)
        if change == "deactivate":
            await service.deactivate_organization(ORG_1)
        else:
            await service.delete_organization(ORG_1, hard_delete=False)
        table["teams"] = []
        await _run_post_commit_callbacks(session)
        assert await _read(worker, table) == [], change
        assert set(redis_db.tokens) == {membership_epoch.membership_epoch_key(ORG_1)}


@pytest.mark.asyncio
async def test_the_team_lookup_asks_for_a_live_user_and_a_live_organisation():
    """#20443: ``get_user_teams`` itself excludes an inactive or soft-deleted user.

    The same holds for a team of an inactive or deleted organisation.
    """
    from sqlalchemy.dialects import postgresql

    import user_management.models  # noqa: F401, PLC0415 -- registers User, Organization
    from autobot_shared.user_management.team_service import TeamService

    session = MagicMock()
    session.execute = AsyncMock(return_value=MagicMock(scalars=lambda: MagicMock(all=lambda: [])))
    await TeamService(session, TenantContext(org_id=ORG_1, user_id=USER_U)).get_user_teams(USER_U)
    sql = str(session.execute.call_args.args[0].compile(dialect=postgresql.dialect()))
    for clause in (
        "users.is_active IS true",
        "users.deleted_at IS NULL",
        "organizations.is_active IS true",
        "organizations.deleted_at IS NULL",
    ):
        assert clause in sql or clause.replace("IS true", "= true") in sql, clause


_DELETED = datetime(2026, 1, 1, tzinfo=timezone.utc)
#: tag -> (organisation columns, user columns); only the first standing is live.
_STANDINGS = [
    ("live", {}, {}),
    ("inactive_user", {}, {"is_active": False}),
    ("deleted_user", {}, {"deleted_at": _DELETED}),
    ("inactive_org", {"is_active": False}, {}),
    ("deleted_org", {"deleted_at": _DELETED}, {}),
]


@pytest_asyncio.fixture
async def team_rows():
    """A real in-memory database holding one team per (user, organisation) standing (#20443)."""
    from tests.helpers._sqlite_test_engine import real_savepoint_session_factory  # noqa: PLC0415
    from user_management.models import Organization, Team, TeamMembership, User  # noqa: PLC0415

    tables = [m.__table__ for m in (Organization, User, Team, TeamMembership)]
    async for factory in real_savepoint_session_factory(tables):
        async with factory() as session:
            for tag, org_state, user_state in _STANDINGS:
                org = Organization(id=uuid.uuid4(), name=tag, slug=tag, **org_state)
                user = User(id=uuid.uuid4(), email=f"{tag}@example.test", username=tag, org_id=org.id, **user_state)
                team = Team(id=uuid.uuid4(), org_id=org.id, name=tag)
                session.add_all([org, user, team])
                await session.flush()
                session.add(TeamMembership(team_id=team.id, user_id=user.id, role="member"))
            await session.commit()
            yield session


@pytest.mark.asyncio
@pytest.mark.parametrize("tag, teams", [(t, 1 if t == "live" else 0) for t, _o, _u in _STANDINGS])
async def test_the_team_lookup_returns_a_team_only_for_a_live_user_in_a_live_organisation(team_rows, tag, teams):
    """#20443: the real query over real rows; a team's org_id is NOT NULL, so no org-less team exists."""
    from autobot_shared.user_management.team_service import TeamService  # noqa: PLC0415
    from user_management.models import User  # noqa: PLC0415

    user_id = (await team_rows.execute(select(User.id).where(User.username == tag))).scalar_one()
    found = await TeamService(team_rows, TenantContext(org_id=None)).get_user_teams(user_id)
    assert [t.name for t in found] == ([tag] * teams)
