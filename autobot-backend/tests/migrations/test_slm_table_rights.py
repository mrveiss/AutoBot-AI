# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SLM's own database role can list and manage AutoBot's users, and reach no other table.

The tables belong to the role that ran the migrations. Before ``migrations.slm_access`` the SLM's role could
open the database and was refused on every table in it. Only a real PostgreSQL has such rights, so these run on
the server of the migration gate; the role is made for one test and dropped after it.
"""

import secrets
import uuid
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from autobot_shared.db_session import async_session_scope
from autobot_shared.user_management import password_epoch
from autobot_shared.user_management.base_service import TenantContext
from migrations import slm_access
from tests.migrations.conftest import requires_postgres, run_alembic

pytestmark = [pytest.mark.migration_gate, requires_postgres]


@pytest.fixture
async def owner(fresh_db_url):
    """The migrated database, opened as the role that owns its tables."""
    upgraded = run_alembic(["upgrade", "head"], fresh_db_url)
    assert upgraded.returncode == 0, upgraded.stderr[-2000:]
    engine = create_async_engine(fresh_db_url)
    yield engine
    await engine.dispose()


@pytest.fixture
async def slm_login(owner, fresh_db_url):
    """A login that may use the database and its schema and owns nothing in it: ``(role name, its URL)``."""
    role, password = f"slm_{uuid.uuid4().hex[:12]}", secrets.token_hex(16)
    async with owner.begin() as conn:
        await conn.execute(text(f"CREATE ROLE {role} LOGIN PASSWORD '{password}'"))
        await conn.execute(text(f"GRANT ALL ON SCHEMA public TO {role}"))
    yield role, make_url(fresh_db_url).set(username=role, password=password).render_as_string(hide_password=False)
    async with owner.begin() as conn:
        await conn.execute(text(f"DROP OWNED BY {role}"))
        await conn.execute(text(f"DROP ROLE {role}"))


@pytest.fixture
def epoch_store(monkeypatch):
    """The sign-in store is Redis: kept in memory here."""
    epochs: dict = {}

    async def get_epoch(subject):
        return epochs.get(subject)

    async def set_epoch(subject, *, now=None):
        epochs[subject] = now
        return now

    password_epoch.use_epoch_store(get_epoch=get_epoch, set_epoch=set_epoch)
    yield epochs
    password_epoch.reset_epoch_store()


async def _run_as(url: str, statement: str):
    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:
            return await conn.execute(text(statement))
    finally:
        await engine.dispose()


def _user_service(session):
    from autobot_shared.user_management.user_service import UserService
    from user_management.models import User

    class _Bound(UserService):
        user_model = User

    return _Bound(session, TenantContext(is_platform_admin=True))


async def test_the_slm_lists_adds_and_hides_users_after_the_grant(owner, slm_login, fresh_db_url, epoch_store):
    role, url = slm_login
    with pytest.raises(ProgrammingError, match="permission denied for table users"):
        await _run_as(url, "SELECT count(*) FROM users")

    assert await slm_access.grant_slm_rights(fresh_db_url, role) == []

    slm = create_async_engine(url)
    sessions = async_sessionmaker(slm, expire_on_commit=False, autoflush=False)
    try:
        async with async_session_scope(sessions) as session:
            created = await _user_service(session).create_user("ops@example.test", "ops_user")
        async with async_session_scope(sessions) as session:
            users, total = await _user_service(session).list_users()
            assert ([user.username for user in users], total) == (["ops_user"], 1)
            assert users[0].user_roles == []
        async with async_session_scope(sessions) as session:
            assert await _user_service(session).delete_user(created.id)
        async with async_session_scope(sessions) as session:
            assert (await _user_service(session).list_users())[1] == 0
    finally:
        await slm.dispose()


@pytest.mark.parametrize(
    "statement",
    ("SELECT count(*) FROM secrets", "DELETE FROM users", "UPDATE roles SET name = name", "DELETE FROM teams"),
)
async def test_it_gets_nothing_else(slm_login, fresh_db_url, statement):
    role, url = slm_login
    assert await slm_access.grant_slm_rights(fresh_db_url, role) == []
    with pytest.raises(ProgrammingError, match="permission denied"):
        await _run_as(url, statement)


async def test_a_role_that_may_not_grant_reports_each_missing_right(slm_login):
    """Run by a login that owns no table, nothing is granted, and the update is told what is missing."""
    _, url = slm_login
    missing = await slm_access.grant_slm_rights(url, "pg_monitor")
    assert {"users: SELECT", "teams: UPDATE", "audit_logs: INSERT"} <= set(missing)


async def test_nothing_is_granted_to_an_unknown_role_or_to_the_owner_itself(owner, fresh_db_url, monkeypatch):
    """An unknown role is not "nothing to do": the SLM uses another name and stays refused under it."""
    granted = AsyncMock()
    monkeypatch.setattr(slm_access, "_grant", granted)
    with pytest.raises(slm_access.SlmRoleMissing):
        await slm_access.grant_slm_rights(fresh_db_url, f"nobody_{uuid.uuid4().hex[:12]}")
    assert await slm_access.grant_slm_rights(fresh_db_url, make_url(fresh_db_url).username) == []
    granted.assert_not_awaited()


@pytest.mark.parametrize(
    ("outcome", "code"),
    (
        (AsyncMock(return_value=[]), 0),
        (AsyncMock(return_value=["users: SELECT"]), 5),
        (AsyncMock(side_effect=OSError), 2),
        (AsyncMock(side_effect=slm_access.SlmRoleMissing("slm_other")), 6),
    ),
)
def test_the_exit_code_tells_the_update_what_happened(monkeypatch, outcome, code):
    monkeypatch.setenv("SLM_POSTGRES_USER", "slm_other")
    monkeypatch.setattr(slm_access, "grant_slm_rights", outcome)
    monkeypatch.setattr(slm_access, "get_url", lambda: "postgresql+asyncpg://unused")
    assert slm_access.main() == code
    assert outcome.await_args.args[1] == "slm_other"
