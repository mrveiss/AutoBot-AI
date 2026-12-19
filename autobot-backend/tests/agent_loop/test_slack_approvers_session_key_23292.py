# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23292: the loop resolves Slack approvers by the chat session id, never by task_id."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import agent_loop.loop as _loop_module
import agent_loop.slack_hook as _hook_module
from agent_loop.loop import AgentLoop
from agent_loop.types import AgentLoopConfig, HumanQuestion, TaskContext
from services.remote_approval_routing import RemoteTarget, TargetState
from services.remote_target_verification import TargetVerdict


class _Stop(Exception):
    """Raised by the fake hook to end _request_approval once the senders are captured."""


def _loop(metadata):
    stream = MagicMock(publish=AsyncMock())
    loop = AgentLoop(event_stream=stream, config=AgentLoopConfig(require_approval_for_sensitive=False))
    loop._current_context = TaskContext(task_id="task-abc", description="d", metadata=metadata)
    return loop


async def _target_state(_self, session_id):
    """A Slack target registered for chat session S1 only."""
    if session_id == "S1":
        return TargetState(
            RemoteTarget(platform="slack", channel_id="C1", allowed_senders=("UOWNER",)), TargetVerdict.HOLDS
        )
    return TargetState(None, TargetVerdict.ABSENT)


def _patches(slack):
    return (
        patch.object(_hook_module.RemoteApprovalRouting, "target_state", _target_state),
        patch.object(_hook_module.config, "slack_approver_ids", ""),
        patch.object(_loop_module, "get_slack_hook", return_value=slack),
        patch.object(_loop_module, "_bus_publish_event", new=AsyncMock()),
    )


async def _ask_senders(metadata):
    slack = MagicMock(ask_human=AsyncMock())
    loop = _loop(metadata)
    hq = HumanQuestion(question_id="q-1", question="why?", iteration=1)
    p = _patches(slack)
    with p[0], p[1], p[2], p[3]:
        await loop._emit_human_question(hq, "task-abc", 5)
    return slack.ask_human.await_args.kwargs["allowed_senders"]


async def _approval_senders(metadata):
    slack = MagicMock(request_approval=AsyncMock(side_effect=_Stop))
    loop = _loop(metadata)
    p = _patches(slack)
    with p[0], p[1], p[2], p[3], pytest.raises(_Stop):
        await loop._request_approval({"tool_name": "t", "args": {}}, "a-1")
    return slack.request_approval.await_args.kwargs["allowed_senders"]


@pytest.mark.asyncio
async def test_ask_human_uses_the_context_session_id():
    assert await _ask_senders({"session_id": "S1"}) == ("UOWNER",)


@pytest.mark.asyncio
async def test_request_approval_uses_the_context_session_id():
    assert await _approval_senders({"session_id": "S1"}) == ("UOWNER",)


@pytest.mark.asyncio
async def test_without_a_session_id_only_the_config_fallback_applies():
    assert await _ask_senders({}) == ()
    assert await _approval_senders({"session_id": ""}) == ()
