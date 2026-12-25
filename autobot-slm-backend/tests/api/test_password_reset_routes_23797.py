# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SLM password resets answer 503 when the old sessions cannot be ended (#23797)."""

import sys
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from autobot_shared.db_session import POST_COMMIT_CALLBACKS, async_session_scope
from autobot_shared.user_management.password_epoch import PasswordEpochWriteError
from autobot_shared.user_management.revocation_outcome import (
    CHANGE_REVOCATION_INCOMPLETE_MESSAGE,
    CHANGE_ROLLED_BACK_MESSAGE,
)
from autobot_shared.user_management.user_service_errors import UserNotFoundError

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _real_orm_import import import_modules_with_real_orm  # noqa: E402

_SLM_ROOT = Path(__file__).resolve().parents[2]
slm_users, autobot_users = import_modules_with_real_orm(
    ("api.slm_users", "api.autobot_users"),
    path_loaded={
        "user_management.schemas.user": _SLM_ROOT / "user_management/schemas/user.py",
        "user_management.services.autobot_database_user_service": _SLM_ROOT
        / "user_management/services/autobot_database_user_service.py",
    },
)[2:]

_ROUTES = [
    (slm_users, "change_slm_user_password", "UserService"),
    (autobot_users, "change_autobot_user_password", "AutobotDatabaseUserService"),
]


def _db():
    """A session as ``async_session_scope`` hands it to the route, with its commit and rollback observed."""
    db = MagicMock(commit=AsyncMock(), rollback=AsyncMock())
    db.info = {}
    db.__aenter__.return_value = db
    return db


async def _reset(module, route, db, queued=()):
    """Run the route inside the real session scope, as the dependency does."""
    payload = module.PasswordChange(new_password="New-passw0rd-for-tests")  # pragma: allowlist secret
    async with async_session_scope(lambda: db) as session:
        session.info[POST_COMMIT_CALLBACKS] = list(queued)  # queued after the scope seeds the list
        return await getattr(module, route)(uuid.uuid4(), payload, {}, session)


@pytest.mark.asyncio
@pytest.mark.parametrize(("module", "route", "service_name"), _ROUTES)
async def test_an_unrecorded_revocation_is_a_503_and_rolls_back(module, route, service_name, monkeypatch):
    change = AsyncMock(side_effect=PasswordEpochWriteError("store down"))
    monkeypatch.setattr(module, service_name, MagicMock(return_value=MagicMock(change_password=change)))
    db = _db()

    with pytest.raises(HTTPException) as refused:
        await _reset(module, route, db)

    assert (refused.value.status_code, refused.value.detail) == (503, CHANGE_ROLLED_BACK_MESSAGE)
    db.commit.assert_not_awaited()
    db.rollback.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(("module", "route", "service_name"), _ROUTES)
async def test_a_failed_second_write_is_a_503_that_says_it_changed(module, route, service_name, monkeypatch):
    monkeypatch.setattr(module, service_name, MagicMock(return_value=MagicMock(change_password=AsyncMock())))
    db = _db()
    failing = AsyncMock(side_effect=PasswordEpochWriteError("store down"))

    with pytest.raises(HTTPException) as refused:
        await _reset(module, route, db, [failing])

    assert (refused.value.status_code, refused.value.detail) == (503, CHANGE_REVOCATION_INCOMPLETE_MESSAGE)
    db.commit.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(("module", "route", "service_name"), _ROUTES)
async def test_an_unknown_user_is_a_404(module, route, service_name, monkeypatch):
    change = AsyncMock(side_effect=UserNotFoundError("no such user"))
    monkeypatch.setattr(module, service_name, MagicMock(return_value=MagicMock(change_password=change)))
    db = _db()

    with pytest.raises(HTTPException) as refused:
        await _reset(module, route, db)

    assert (refused.value.status_code, refused.value.detail) == (404, "User not found")
    db.commit.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("module", "route", "service_name"), _ROUTES)
async def test_a_reset_needs_no_current_password_and_is_committed(module, route, service_name, monkeypatch):
    change = AsyncMock()
    monkeypatch.setattr(module, service_name, MagicMock(return_value=MagicMock(change_password=change)))
    db = _db()

    assert await _reset(module, route, db) == {"message": "Password updated successfully"}
    assert change.await_args.kwargs["require_current"] is False
    db.commit.assert_awaited()
