# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An organization takes no more active users than its limit, whichever way they come in (#24104).

On a real SQLite database. That two requests at the same moment cannot share the last place needs row
locks, and is tested on PostgreSQL in ``tests/migrations/test_user_limit_race_24104.py``.
"""

from __future__ import annotations

import uuid
from typing import AsyncIterator
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from fastapi import HTTPException

from api.user_management.users import activate_user, create_user
from autobot_shared.user_management.sso_account_policy import new_account_refusal
from autobot_shared.user_management.user_limit import count_active_users, refuse_beyond_user_limit
from autobot_shared.user_management.user_service_errors import UserLimitError
from tests.helpers._sqlite_test_engine import real_savepoint_session_factory
from user_management.models import Organization, Role, User, UserRole
from user_management.schemas import UserCreate
from user_management.services.user_service import UserService

_ORG = uuid.uuid5(uuid.NAMESPACE_DNS, "org.user-limit.test")
_OTHER = uuid.uuid5(uuid.NAMESPACE_DNS, "other.user-limit.test")
_TEXT = r"reached its user limit \({} active users\)"


@pytest_asyncio.fixture
async def session() -> AsyncIterator:
    # An activation loads the user with its roles.
    tables = [Organization.__table__, User.__table__, Role.__table__, UserRole.__table__]
    async for factory in real_savepoint_session_factory(tables):
        async with factory() as opened:
            yield opened


async def _organization(session, limit: int, org_id: uuid.UUID = _ORG) -> None:  # noqa: ANN001
    session.add(Organization(id=org_id, name=str(org_id), slug=str(org_id), settings={}, max_users=limit))
    await session.flush()


def _service(session) -> UserService:  # noqa: ANN001
    service = UserService(session)
    service._audit_log = AsyncMock()  # writes to a table that this database lacks
    service._queue_membership_epoch_bumps = AsyncMock()  # reads the teams' tables
    return service


async def _add(session, name: str, org_id: uuid.UUID | None = _ORG) -> User:  # noqa: ANN001
    return await _service(session).create_user(email=f"{name}@example.com", username=name, org_id=org_id)


@pytest.mark.asyncio
async def test_a_new_user_beyond_the_limit_is_refused(session) -> None:  # noqa: ANN001
    await _organization(session, 2)
    await _add(session, "ada")
    await _add(session, "bob")

    with pytest.raises(UserLimitError, match=_TEXT.format(2)):
        await _add(session, "cid")

    assert await count_active_users(session, User, _ORG) == 2


@pytest.mark.asyncio
async def test_a_deactivated_user_leaves_a_place_and_needs_one_to_come_back(session) -> None:  # noqa: ANN001
    await _organization(session, 1)
    ada = await _add(session, "ada")
    ada.is_active = False
    bob = await _add(session, "bob")

    with pytest.raises(UserLimitError, match=_TEXT.format(1)):
        await _service(session).activate_user(ada.id)
    assert ada.is_active is False

    bob.is_active = False
    await _service(session).activate_user(ada.id)
    await _service(session).activate_user(ada.id)  # a repeat for an active user takes no second place
    assert ada.is_active is True


@pytest.mark.asyncio
async def test_an_account_that_was_activated_meanwhile_does_not_take_a_second_place(session) -> None:  # noqa: ANN001
    """The second of two activations of one account finds it active once it has the lock."""
    await _organization(session, 1)
    ada = await _add(session, "ada")

    await refuse_beyond_user_limit(session, User, _ORG, activating=ada.id)
    with pytest.raises(UserLimitError):
        await refuse_beyond_user_limit(session, User, _ORG)


@pytest.mark.asyncio
async def test_a_password_is_hashed_before_the_place_is_locked(session, monkeypatch) -> None:  # noqa: ANN001
    order: list[str] = []
    service = _service(session)
    monkeypatch.setattr(service, "hash_password", lambda _password: order.append("hashed") or "hash")

    async def _asked(*_args) -> None:
        order.append("asked")

    monkeypatch.setitem(UserService.create_user.__globals__, "refuse_beyond_user_limit", _asked)
    await service.create_user(email="ada@example.com", username="ada", password="x" * 12)
    assert order == ["hashed", "asked"]


@pytest.mark.asyncio
async def test_a_first_single_sign_on_beyond_the_limit_is_refused(session) -> None:  # noqa: ANN001
    await _organization(session, 1)
    identity = {"username": "bob"}
    assert await new_account_refusal(session, User, _ORG, identity) is None

    await _add(session, "ada")

    assert "user limit (1 active users)" in await new_account_refusal(session, User, _ORG, identity)
    assert await new_account_refusal(session, User, None, identity) is None  # a provider for every organization


@pytest.mark.asyncio
@pytest.mark.parametrize("org_id", [_ORG, None])
async def test_without_a_limit_nobody_is_refused(session, org_id) -> None:  # noqa: ANN001
    await _organization(session, -1)
    for name in ("ada", "bob", "cid"):
        await _add(session, name, org_id)


@pytest.mark.asyncio
async def test_a_lowered_limit_removes_nobody_and_stops_new_ones(session) -> None:  # noqa: ANN001
    await _organization(session, -1)
    await _organization(session, 1, _OTHER)
    ada = await _add(session, "ada")
    await _add(session, "bob")
    (await session.get(Organization, _ORG)).max_users = 1

    with pytest.raises(UserLimitError):
        await _add(session, "cid")
    ada.is_active = False
    with pytest.raises(UserLimitError):  # one is left, and one is allowed
        await _add(session, "cid")

    assert await count_active_users(session, User, _ORG) == 1
    await _add(session, "dan", _OTHER)  # another organization has places of its own


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["create", "activate"])
async def test_the_routes_answer_with_the_limit(route) -> None:  # noqa: ANN001
    refusal = UserLimitError(5)
    service = AsyncMock(create_user=AsyncMock(side_effect=refusal), activate_user=AsyncMock(side_effect=refusal))
    asked = (UserCreate(email="a@example.com", username="ada"), service) if route == "create" else (_ORG, service)

    with pytest.raises(HTTPException) as answer:
        await (create_user if route == "create" else activate_user)(*asked)

    assert (answer.value.status_code, answer.value.detail) == (409, str(refusal))
