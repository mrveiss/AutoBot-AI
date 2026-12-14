# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SLM user PATCH routes map errors by type: 404 not found, 409 duplicate, anything else is a 500 (#20505)."""

import sys
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from autobot_shared.user_management.user_service_errors import DuplicateUserError, UserNotFoundError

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
    (slm_users, "update_slm_user", "UserService"),
    (autobot_users, "update_autobot_user", "AutobotDatabaseUserService"),
]


def _db():
    return MagicMock(commit=AsyncMock(), rollback=AsyncMock())


def _service(error):
    return MagicMock(return_value=MagicMock(update_user=AsyncMock(side_effect=error)))


async def _patch(module, route):
    updates = module.UserUpdate(email="taken@example.com")
    return await getattr(module, route)(uuid.uuid4(), updates, {}, _db())


@pytest.mark.asyncio
@pytest.mark.parametrize(("module", "route", "service_name"), _ROUTES)
async def test_a_missing_user_is_a_404(module, route, service_name, monkeypatch):
    monkeypatch.setattr(module, service_name, _service(UserNotFoundError("gone")))
    with pytest.raises(HTTPException) as refused:
        await _patch(module, route)
    assert refused.value.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize(("module", "route", "service_name"), _ROUTES)
async def test_a_duplicate_is_a_409_naming_the_field_not_the_value(module, route, service_name, monkeypatch):
    monkeypatch.setattr(module, service_name, _service(DuplicateUserError("taken", field="email")))
    with pytest.raises(HTTPException) as refused:
        await _patch(module, route)
    assert refused.value.status_code == 409
    assert refused.value.detail == "A user with this email already exists"
    assert "taken@example.com" not in refused.value.detail


@pytest.mark.asyncio
@pytest.mark.parametrize(("module", "route", "service_name"), _ROUTES)
async def test_any_other_failure_is_not_converted_to_a_404(module, route, service_name, monkeypatch):
    monkeypatch.setattr(module, service_name, _service(RuntimeError("db down")))
    with pytest.raises(RuntimeError):  # unhandled: the app answers 500
        await _patch(module, route)


@pytest.mark.asyncio
@pytest.mark.parametrize(("module", "route", "service_name"), _ROUTES)
async def test_an_integrity_error_propagates_not_a_409(module, route, service_name, monkeypatch):
    monkeypatch.setattr(module, service_name, _service(IntegrityError("stmt", {}, Exception("dup"))))
    with pytest.raises(IntegrityError):
        await _patch(module, route)
