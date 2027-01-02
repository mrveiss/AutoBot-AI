# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A user answer of the admin console names the roles the user holds (#24622).

Both user routers, with the real ``User`` models and user service on a real SQLite database. Only the audit
write and the permission-cache clear are stood in.
"""

import sys
import uuid
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from autobot_shared.user_management.schemas.user import UserResponse, UserRolesNotLoadedError

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _real_orm_import import (  # noqa: E402
    SLM_ROOT,
    USER_SERVICE_BASE_LAYER,
    import_modules_with_real_orm,
    real_modules_swapped,
)

_IMPORT_NAMES = (
    "user_management",
    "user_management.models",
    "user_management.models.api_key",
    "user_management.models.user",
    "user_management.schemas",
    *USER_SERVICE_BASE_LAYER,
    "autobot_shared.user_management.user_service",
    "user_management.services",
    "user_management.services.base_service",
    "user_management.services.organization_service",
    "user_management.services.team_service",
    "user_management.services.user_service",
    "user_management.services.autobot_database_user_service",
    "api.slm_users",
    "api.autobot_users",
)
_LOADED = dict(
    zip(
        ("user_management.schemas.user", *_IMPORT_NAMES),
        import_modules_with_real_orm(
            _IMPORT_NAMES,
            path_loaded={"user_management.schemas.user": SLM_ROOT / "user_management/schemas/user.py"},
        ),
    )
)
models = _LOADED["user_management.models"]
UserService = _LOADED["user_management.services.user_service"].UserService
TenantContext = _LOADED["user_management.services.base_service"].TenantContext
slm_users = _LOADED["api.slm_users"]
autobot_users = _LOADED["api.autobot_users"]

with real_modules_swapped():
    from sqlalchemy import event, select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.ext.compiler import compiles
    from sqlalchemy.orm import selectinload


@compiles(type(models.User.__table__.c.preferences.type), "sqlite")
def _jsonb_as_json(element, compiler, **kw):  # noqa: ANN001
    return "JSON"


_APPS = {
    "slm": (slm_users, "create_slm_user", "list_slm_users", "get_slm_user", "update_slm_user"),
    "autobot": (autobot_users, "create_autobot_user", "list_autobot_users", "get_autobot_user", "update_autobot_user"),
}


@pytest_asyncio.fixture
async def database(monkeypatch):
    """``(engine, session maker)`` of an empty users database, with the sessions set up as the SLM's are."""
    monkeypatch.setattr(UserService, "_audit_log", AsyncMock())  # its table is not created here
    monkeypatch.setattr(UserService, "_clear_permission_cache", AsyncMock())  # no live Redis
    tables = [m.__table__ for m in (models.Organization, models.User, models.Role, models.UserRole)]
    with real_modules_swapped():
        engine = create_async_engine("sqlite+aiosqlite://")  # canonical: ignore py-adhoc-db-engine (test)
        async with engine.begin() as conn:
            await conn.run_sync(models.User.metadata.create_all, tables=tables)
        options = {"expire_on_commit": False, "autoflush": False}
        maker = async_sessionmaker(engine, **options)  # canonical: ignore py-adhoc-db-engine (test)
        yield engine, maker
        await engine.dispose()


def _role(name: str):  # noqa: ANN202
    return models.Role(id=uuid.uuid5(uuid.NAMESPACE_DNS, name), name=name, description="d", is_system=False)


def _user(username: str, *roles):  # noqa: ANN002, ANN202
    return models.User(
        id=uuid.uuid5(uuid.NAMESPACE_DNS, username),
        email=f"{username}@example.com",
        username=username,
        preferences={},
        user_roles=[models.UserRole(role=role) for role in roles],
    )


async def _store(maker, *rows) -> None:  # noqa: ANN001
    async with maker() as db:
        db.add_all(rows)
        await db.commit()


def _names(user) -> list[str]:  # noqa: ANN001
    return sorted(role.name for role in user.roles)


@contextmanager
def _statements(engine):  # noqa: ANN001
    """Collect every statement the database is sent inside the block."""
    sent: list[str] = []

    def record(conn, cursor, statement, *_rest) -> None:  # noqa: ANN001
        sent.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", record)
    try:
        yield sent
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", record)


async def _list(app: str, maker):  # noqa: ANN001, ANN202
    module, _create, listing, _get, _update = _APPS[app]
    async with maker() as db:
        return await getattr(module, listing)(skip=0, limit=100, search=None, current_user={}, db=db)


@pytest.mark.asyncio
@pytest.mark.parametrize("app", _APPS)
async def test_the_list_get_and_update_answers_name_the_roles_each_user_holds(database, app):
    _engine, maker = database
    module, _create, _listing, get, update = _APPS[app]
    alice = _user("alice", _role("editor"), _role("reader"))
    await _store(maker, alice, _user("bob"))

    listed = await _list(app, maker)
    async with maker() as db:
        fetched = await getattr(module, get)(alice.id, current_user={}, db=db)
    async with maker() as db:
        changes = module.UserUpdate(display_name="A")
        updated = await getattr(module, update)(alice.id, changes, current_user={}, db=db)

    assert {user.username: _names(user) for user in listed.users} == {"alice": ["editor", "reader"], "bob": []}
    assert _names(fetched) == ["editor", "reader"]
    assert (updated.display_name, _names(updated)) == ("A", ["editor", "reader"])


@pytest.mark.asyncio
@pytest.mark.parametrize("app", _APPS)
@pytest.mark.parametrize("roles", [["editor", "reader"], []], ids=["two-roles", "no-role"])
async def test_the_create_answer_names_the_roles_given(database, app, roles):
    _engine, maker = database
    module, create = _APPS[app][:2]
    await _store(maker, _role("editor"), _role("reader"))
    payload = module.UserCreate(
        email="carol@example.com", username="carol", role_ids=[_role(name).id for name in roles]
    )

    async with maker() as db:
        created = await getattr(module, create)(payload, current_user={}, db=db)

    assert (created.username, _names(created)) == ("carol", roles)


@pytest.mark.asyncio
@pytest.mark.parametrize("app", _APPS)
async def test_a_longer_list_sends_no_more_statements(database, app):
    engine, maker = database
    await _store(maker, _user("alice", _role("editor")))
    with _statements(engine) as for_one:
        await _list(app, maker)

    await _store(maker, _user("bob", _role("reader")), _user("carol", _role("writer")))
    with _statements(engine) as for_three:
        page = await _list(app, maker)

    assert sorted(_names(user) for user in page.users) == [["editor"], ["reader"], ["writer"]]
    assert len(for_one) == len(for_three)


@pytest.mark.asyncio
async def test_a_user_row_without_loaded_roles_is_refused_and_nothing_is_queried(database):
    engine, maker = database
    alice = _user("alice", _role("editor"))
    await _store(maker, alice)
    by_id = select(models.User).where(models.User.id == alice.id)

    async with maker() as db:
        row = (await db.execute(by_id)).scalar_one()
        with _statements(engine) as sent, pytest.raises(UserRolesNotLoadedError, match="user_roles"):
            UserResponse.model_validate(row)
    async with maker() as db:
        row = (await db.execute(by_id.options(selectinload(models.User.user_roles)))).scalar_one()
        with pytest.raises(UserRolesNotLoadedError, match="role is not loaded"):
            UserResponse.model_validate(row)

    assert sent == []
