# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#18395, #22420: the bootstrap admin is committed by the helper, for a caller whose session never commits."""

import importlib.util
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared.user_management.user_service_errors import DuplicateUserError

# The slm-backend conftest stubs ``user_management.services`` (so ``import admin_bootstrap`` hands back a MagicMock)
# and ``sqlalchemy`` (so the real shared Role model cannot be built). Exec the real file, unregistered, with a Role
# stand-in bound only for that exec: these tests drive the commit, not the SQL, and the session double ignores the
# statement. Nothing leaks into other test modules.
_spec = importlib.util.spec_from_file_location(
    "admin_bootstrap_under_test", Path(__file__).resolve().parents[2] / "user_management/services/admin_bootstrap.py"
)
bootstrap = importlib.util.module_from_spec(_spec)  # type: ignore[arg-type]
# Set then pop that one key: a whole-dict restore would also drop modules first imported during the exec.
_ROLE = "autobot_shared.user_management.models.role"
_previous_role = sys.modules.get(_ROLE)
sys.modules[_ROLE] = SimpleNamespace(Role=MagicMock(name="Role"))
try:
    _spec.loader.exec_module(bootstrap)  # type: ignore[union-attr]
finally:
    if _previous_role is None:
        sys.modules.pop(_ROLE, None)
    else:  # the real model must stay registered: a second load would declare its table twice
        sys.modules[_ROLE] = _previous_role


def _session(role_ids: list[uuid.UUID]) -> SimpleNamespace:
    """A session double with no auto-commit: only an explicit ``commit`` call persists anything."""
    result = MagicMock()
    result.scalars.return_value.first.return_value = role_ids[0] if role_ids else None
    return SimpleNamespace(execute=AsyncMock(return_value=result), commit=AsyncMock())


async def _create(session: SimpleNamespace, create_user: AsyncMock, **kwargs: str) -> bool:
    with patch.object(bootstrap, "UserService", return_value=SimpleNamespace(create_user=create_user)):
        return await bootstrap.create_admin_user(session, "pw", **kwargs)


@pytest.mark.asyncio
async def test_a_created_admin_is_committed() -> None:
    session = _session([uuid.uuid4()])
    assert await _create(session, AsyncMock()) is True
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_an_existing_admin_is_not_committed() -> None:
    session = _session([uuid.uuid4()])
    assert await _create(session, AsyncMock(side_effect=DuplicateUserError("x", "email"))) is False
    session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_email_default_is_the_helpers_one_and_a_given_one_wins() -> None:
    create = AsyncMock()
    await _create(_session([uuid.uuid4()]), create)
    assert create.await_args.kwargs["email"] == bootstrap.ADMIN_EMAIL
    await _create(_session([uuid.uuid4()]), create, email="ops@example.test")
    assert create.await_args.kwargs["email"] == "ops@example.test"


@pytest.mark.asyncio
async def test_an_unseeded_admin_role_warns_and_still_creates_the_admin() -> None:
    session, create = _session([]), AsyncMock()
    with patch.object(bootstrap.logger, "warning") as warned:
        assert await _create(session, create) is True
    warned.assert_called_once()
    assert create.await_args.kwargs["role_ids"] == []
