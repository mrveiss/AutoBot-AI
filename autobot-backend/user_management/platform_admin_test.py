# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The shared live platform-admin read (#23133)."""

import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest

from user_management.platform_admin import is_platform_admin


def _session(flag):
    answer = MagicMock()
    answer.scalar_one_or_none.return_value = flag
    return MagicMock(execute=AsyncMock(return_value=answer))


@pytest.mark.asyncio
async def test_a_flagged_user_is_an_admin_and_the_query_names_that_user():
    user_id = uuid.uuid4()
    session = _session(True)

    assert await is_platform_admin(session, str(user_id)) is True
    assert user_id in session.execute.await_args.args[0].compile().params.values()


@pytest.mark.asyncio
async def test_an_unflagged_user_is_not_an_admin():
    assert await is_platform_admin(_session(False), str(uuid.uuid4())) is False


@pytest.mark.asyncio
async def test_a_missing_user_is_not_an_admin():
    assert await is_platform_admin(_session(None), str(uuid.uuid4())) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["not-a-uuid", "", None, 7])
async def test_a_malformed_id_is_not_an_admin_and_costs_no_query(bad):
    session = _session(True)

    assert await is_platform_admin(session, bad) is False
    session.execute.assert_not_awaited()
