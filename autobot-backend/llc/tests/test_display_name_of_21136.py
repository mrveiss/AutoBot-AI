# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""`display_name_of` is the single-user form of `member_people` (#21136)."""

import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest

from user_management import people


@pytest.mark.asyncio
async def test_returns_the_resolved_name(monkeypatch):
    uid = uuid.uuid4()
    lookup = AsyncMock(return_value=({uid: "Alice A"}, {uid: True}))
    monkeypatch.setattr(people, "member_people", lookup)
    assert await people.display_name_of(MagicMock(), uid) == "Alice A"
    lookup.assert_awaited_once()
    assert lookup.await_args.args[1] == [uid]


@pytest.mark.asyncio
async def test_unknown_user_is_none(monkeypatch):
    monkeypatch.setattr(people, "member_people", AsyncMock(return_value=({}, {})))
    assert await people.display_name_of(MagicMock(), uuid.uuid4()) is None
