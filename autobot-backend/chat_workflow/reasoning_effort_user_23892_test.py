# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A saved reasoning effort is the verified user's, never that of an id in the request body (#23892)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from autobot_shared.ai_lines import VERIFIED_USER_KEY
from chat_workflow.reasoning_kwargs import effort_context, resolve_reasoning_effort
from chat_workflow.session_role import apply_auth_role

pytestmark = pytest.mark.asyncio


async def _resolve(context: dict):
    saved = AsyncMock(return_value=SimpleNamespace(reasoning_effort="high"))
    with patch("api.users._get_user_preferences_from_redis", saved):
        return await resolve_reasoning_effort(context), saved


async def test_the_signed_in_users_saved_value_applies_when_the_body_names_no_user():
    effort, saved = await _resolve(apply_auth_role({}, "user", {"user_id": "user-alice"}))

    assert effort == "high"
    saved.assert_awaited_once_with("user-alice")


@pytest.mark.parametrize("scope", [None, {"user_id": "user-alice"}], ids=["no user", "another user"])
async def test_an_id_from_the_body_is_never_looked_up(scope):
    context = {**apply_auth_role({}, "user", scope), "user_id": "user-bob"}  # an id no overlay put there

    _effort, saved = await _resolve(context)

    assert [call.args[0] for call in saved.await_args_list] == ([scope["user_id"]] if scope else [])


async def test_a_value_sent_with_the_message_wins():
    effort, saved = await _resolve({"reasoning_effort": "low", VERIFIED_USER_KEY: "user-alice"})

    assert effort == "low"
    saved.assert_not_awaited()


async def test_the_direct_route_looks_up_its_authenticated_user():
    effort, saved = await _resolve(effort_context(None, "user-alice"))

    assert effort == "high"
    saved.assert_awaited_once_with("user-alice")
