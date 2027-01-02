# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""AutoBot's users and teams pages: a damaged record hides no other, and each failure keeps its own status."""

import sys
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient

from autobot_shared.paths import project_root
from autobot_shared.user_management.schemas.user import UserRolesNotLoadedError

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _real_orm_import import REAL_MODULES, SLM_ROOT, import_modules_with_real_orm  # noqa: E402

autobot_users = import_modules_with_real_orm(
    ("api.autobot_users",),
    path_loaded={
        "user_management.schemas.user": SLM_ROOT / "user_management/schemas/user.py",
        "user_management.services.autobot_database_user_service": SLM_ROOT
        / "user_management/services/autobot_database_user_service.py",
    },
)[-1]
users_db = import_modules_with_real_orm(
    (),
    path_loaded={
        "autobot_shared.user_management.database": project_root() / "autobot_shared/user_management/database.py",
        "user_management.database": SLM_ROOT / "user_management" / "database.py",
    },
)[-1]
db_errors = REAL_MODULES["sqlalchemy.exc"]  # the classes users_db was loaded with


def _user(username: str, **changes) -> SimpleNamespace:
    now = datetime(2026, 5, 1, tzinfo=timezone.utc)
    stored = dict(
        id=uuid.uuid4(),
        email=f"{username}@example.test",
        username=username,
        display_name=None,
        bio=None,
        avatar_url=None,
        org_id=None,
        is_active=True,
        is_verified=False,
        mfa_enabled=False,
        is_platform_admin=False,
        preferences={},
        roles=[],
        last_login_at=None,
        created_at=now,
        updated_at=now,
    )
    return SimpleNamespace(**stored | changes)


async def _listed(monkeypatch, users: list):
    service = MagicMock(list_users=AsyncMock(return_value=(users, len(users))))
    monkeypatch.setattr(autobot_users, "AutobotDatabaseUserService", MagicMock(return_value=service))
    return await autobot_users.list_autobot_users(skip=0, limit=100, search=None, current_user={}, db=MagicMock())


async def test_a_damaged_record_is_counted_and_hides_no_other(monkeypatch):
    logged = MagicMock()
    monkeypatch.setattr(autobot_users.logger, "error", logged)
    damaged = _user("damaged", preferences=None)

    page = await _listed(monkeypatch, [_user("first"), damaged, _user("last")])

    assert [user.username for user in page.users] == ["first", "last"]
    assert (page.total, page.unreadable) == (3, 1)
    line = logged.call_args.args[0] % logged.call_args.args[1:]
    assert str(damaged.id) in line and "preferences" in line
    assert "damaged@example.test" not in line


async def test_a_page_of_sound_records_reports_none(monkeypatch):
    page = await _listed(monkeypatch, [_user("first"), _user("last")])
    assert (len(page.users), page.unreadable) == (2, 0)


async def test_a_row_that_names_no_roles_is_our_fault_and_is_not_counted_as_damaged(monkeypatch):
    unloaded = _user("unloaded")
    del unloaded.roles

    with pytest.raises(UserRolesNotLoadedError):
        await _listed(monkeypatch, [_user("first"), unloaded])


class _DriverError(Exception):
    """The driver's error under SQLAlchemy's, with its state code."""

    def __init__(self, sqlstate: str) -> None:
        super().__init__("the driver's words")
        self.sqlstate = sqlstate


def _wrapped(kind: str, sqlstate: str) -> Exception:
    return getattr(db_errors, kind)("SELECT 1", {}, _DriverError(sqlstate))


def _answer_when_the_query_raises(monkeypatch, error: Exception):
    """One request through the real dependency, on a session whose query fails with *error*."""

    @asynccontextmanager
    async def session():
        yield MagicMock()

    monkeypatch.setattr(users_db, "get_autobot_session", session)
    app = FastAPI()

    @app.get("/users")
    async def read(db=Depends(users_db.get_autobot_db)):
        raise error

    return TestClient(app, raise_server_exceptions=False).get("/users")


class _RefusedLogin(Exception):
    """As the driver raises it when the connect is refused: not wrapped, with its state code."""

    sqlstate = "28000"


@pytest.mark.parametrize(
    "error",
    (
        _wrapped("ProgrammingError", "42501"),
        db_errors.OperationalError("SELECT 1", {}, Exception("the connection was closed")),
        ConnectionRefusedError("no listener"),
        OSError("every address failed"),
        _RefusedLogin("no such login"),
    ),
    ids=("no right", "closed", "no listener", "no address", "no login"),
)
def test_a_database_that_cannot_serve_is_a_503_without_its_own_words(monkeypatch, error):
    answer = _answer_when_the_query_raises(monkeypatch, error)
    assert answer.status_code == 503
    assert answer.json() == {"detail": users_db._AUTOBOT_USERS_NOT_USABLE}


@pytest.mark.parametrize(
    "error",
    (ValueError("a bug"), _wrapped("ProgrammingError", "42703"), FileNotFoundError("a file of ours")),
    ids=("code", "statement", "file"),
)
def test_a_fault_of_our_own_stays_a_500(monkeypatch, error):
    assert _answer_when_the_query_raises(monkeypatch, error).status_code == 500


async def _delete_when_the_service_raises(monkeypatch, error: Exception):
    service = MagicMock(delete_user=AsyncMock(side_effect=error))
    monkeypatch.setattr(autobot_users, "AutobotDatabaseUserService", MagicMock(return_value=service))
    monkeypatch.setattr(autobot_users, "reraise_database_fault", users_db.reraise_database_fault)
    await autobot_users.delete_autobot_user(uuid.uuid4(), current_user={}, db=MagicMock())


async def test_a_catch_all_lets_a_database_error_through(monkeypatch):
    error = db_errors.OperationalError("SELECT 1", {}, Exception("the connection was closed"))
    with pytest.raises(db_errors.OperationalError):
        await _delete_when_the_service_raises(monkeypatch, error)


async def test_a_missing_row_stays_a_404(monkeypatch):
    with pytest.raises(HTTPException) as refused:
        await _delete_when_the_service_raises(monkeypatch, ValueError("no such user"))
    assert refused.value.status_code == 404


@pytest.mark.parametrize(
    "error",
    (_wrapped("IntegrityError", "23505"), _wrapped("DataError", ""), _wrapped("DBAPIError", "22021")),
    ids=("integrity", "data", "asyncpg"),
)
def test_a_value_the_database_refuses_stays_with_the_route(error):
    """asyncpg's refused value, such as a NUL character in a name, comes as a plain DBAPIError with its state."""
    assert users_db.reraise_database_fault(error) is None


def test_another_plain_database_error_passes_the_catch_all():
    error = _wrapped("DBAPIError", "XX000")
    with pytest.raises(db_errors.DBAPIError):
        users_db.reraise_database_fault(error)
