# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The user search tells two people of one name apart (#18906): choosing one gives that person access."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from api.user_management.users import _search_users_from_db


@pytest.mark.asyncio
async def test_only_people_who_share_a_name_are_shown_with_their_username():
    people = [("1", "Alex Smith", "asmith"), ("2", "Bo Lee", "blee"), ("3", "Alex Smith", "alex2")]
    users = [SimpleNamespace(id=i, full_name=name, username=username) for i, name, username in people]
    service = SimpleNamespace(list_users=AsyncMock(return_value=(users, len(users))))

    answer = await _search_users_from_db(service, "", 10)

    assert [user.name for user in answer.users] == ["Alex Smith (asmith)", "Bo Lee", "Alex Smith (alex2)"]
