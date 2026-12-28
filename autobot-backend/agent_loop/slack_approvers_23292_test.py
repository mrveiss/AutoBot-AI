# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23292: agent-loop Slack approvals carry their approver set, or say they are web-only."""

import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import agent_loop.slack_hook as hook_module
from services.remote_approval_routing import RemoteTarget, TargetState
from services.remote_target_verification import TargetVerdict


def _hook():
    hook = hook_module._SlackHook.__new__(hook_module._SlackHook)
    hook._integration = MagicMock(request_approval=AsyncMock(return_value={"ok": True}))
    hook._approvals_channel = "#a"
    hook._notifications_channel = "#n"
    return hook


def _routing(target, verdict=None):
    verdict = verdict or (TargetVerdict.HOLDS if target is not None else TargetVerdict.ABSENT)
    state = TargetState(target, verdict)
    return patch.object(hook_module.RemoteApprovalRouting, "target_state", AsyncMock(return_value=state))


@pytest.mark.asyncio
async def test_the_slack_target_senders_are_resolved():
    with _routing(RemoteTarget(platform="slack", channel_id="C1", allowed_senders=("U1", "U2"))):
        assert await hook_module.resolve_slack_approvers("t-1") == ("U1", "U2")


@pytest.mark.asyncio
async def test_a_non_slack_target_falls_back_to_the_configured_approvers():
    target = RemoteTarget(platform="telegram", channel_id="C1", allowed_senders=("T1",))
    with _routing(target), patch.object(hook_module.config, "slack_approver_ids", " U9 , U8,,"):
        assert await hook_module.resolve_slack_approvers("t-1") == ("U9", "U8")


@pytest.mark.asyncio
async def test_no_target_and_no_config_resolves_nobody():
    with _routing(None), patch.object(hook_module.config, "slack_approver_ids", ""):
        assert await hook_module.resolve_slack_approvers("t-1") == ()
        assert await hook_module.resolve_slack_approvers(None) == ()


@pytest.mark.asyncio
async def test_request_approval_and_ask_human_pass_the_senders_through():
    hook = _hook()
    await hook.request_approval("a-1", "t", "d", allowed_senders=("U1",))
    await hook.ask_human("q-1", "why?", task_id="t-1", allowed_senders=("U2",))
    sent = [c.args[0]["allowed_senders"] for c in hook._integration.request_approval.await_args_list]
    assert sent == [["U1"], ["U2"]]


@pytest.mark.asyncio
async def test_an_empty_set_logs_a_web_ui_only_warning(caplog):
    hook = _hook()
    with caplog.at_level(logging.WARNING):
        await hook.request_approval("a-1", "t", "d")
        await hook.ask_human("q-1", "why?")
    warned = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warned) == 2 and all("web UI" in m for m in warned)


@pytest.mark.asyncio
async def test_a_non_empty_set_logs_no_warning(caplog):
    with caplog.at_level(logging.WARNING):
        await _hook().request_approval("a-1", "t", "d", allowed_senders=("U1",))
    assert not [r for r in caplog.records if r.levelno == logging.WARNING]


@pytest.mark.asyncio
@pytest.mark.parametrize("verdict", [TargetVerdict.UNKNOWN, TargetVerdict.DROP])
async def test_a_registered_target_that_cannot_be_confirmed_admits_nobody_not_the_config_list(verdict):
    with _routing(None, verdict), patch.object(hook_module.config, "slack_approver_ids", "U9"):
        assert await hook_module.resolve_slack_approvers("t-1") == ()


@pytest.mark.asyncio
async def test_contrast_no_registered_target_falls_back_to_the_config_list():
    with _routing(None, TargetVerdict.ABSENT), patch.object(hook_module.config, "slack_approver_ids", "U9"):
        assert await hook_module.resolve_slack_approvers("t-1") == ("U9",)
