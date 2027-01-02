# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Who may listen to a conversation (#14814, #17428, #14822).

A conversation's events are published on ``chat:{id}`` or ``session:{id}``, and
``_authorize_channel`` decides who may subscribe. It fails closed: an owner that
cannot be resolved denies.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from api.live_events import _authorize_channel

_ALICE = {"user_id": "u1", "username": "alice", "role": "user"}


def _with_manager(manager):
    return patch(
        "utils.resource_factory.ResourceFactory.get_initialized_chat_history_manager",
        return_value=manager,
    )


def _owned_by(owner):
    return MagicMock(get_session_company=AsyncMock(return_value=None), get_session_owner=AsyncMock(return_value=owner))


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", ["chat:s1", "session:s1"])
@pytest.mark.parametrize("owner,allowed", [("alice", True), ("u1", True), ("bob", False), (None, False)])
async def test_only_the_recorded_owner_may_subscribe(channel, owner, allowed):
    with _with_manager(_owned_by(owner)):
        assert await _authorize_channel(channel, _ALICE) is allowed


@pytest.mark.asyncio
async def test_an_owner_lookup_that_fails_denies():
    manager = _owned_by("alice")
    manager.get_session_owner.side_effect = RuntimeError("store unavailable")
    with _with_manager(manager):
        assert await _authorize_channel("chat:s1", _ALICE) is False


@pytest.mark.asyncio
async def test_no_history_manager_denies():
    with _with_manager(None):
        assert await _authorize_channel("chat:s1", _ALICE) is False
