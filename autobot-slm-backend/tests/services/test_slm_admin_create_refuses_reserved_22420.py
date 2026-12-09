# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``AuthService.create_user`` refuses a reserved name at the insert, not only in the request schema (#22420)."""

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from autobot_shared.user_management.user_service_errors import ReservedUsernameError  # noqa: E402
from services.auth import AuthService  # noqa: E402


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["default", "DEFAULT", "Default"])
async def test_a_reserved_name_is_refused_before_any_row_is_written(name):
    db = MagicMock(add=MagicMock(), commit=AsyncMock(), execute=AsyncMock())
    data = SimpleNamespace(username=name, password="long-enough-pw", is_admin=False)  # no schema, as a direct caller
    with pytest.raises(ReservedUsernameError):
        await AuthService().create_user(db, data)
    db.add.assert_not_called()
    db.execute.assert_not_awaited()
