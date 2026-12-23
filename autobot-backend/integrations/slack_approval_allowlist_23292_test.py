# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23292: a Slack thread verdict counts only from an allowed approver (fail closed)."""

from autobot_shared.fake_credentials import slack_bot_token
from unittest.mock import AsyncMock

import pytest

from integrations.base import IntegrationConfig
from integrations.slack_integration import SlackNotificationIntegration


@pytest.fixture
def slack():
    return SlackNotificationIntegration(
        IntegrationConfig(name="slack", provider="slack", token=slack_bot_token(), base_url="https://slack.com/api")
    )


async def _check(slack, allowed, messages):
    info = {"channel": "C1", "thread_ts": "1.0"}
    if allowed is not None:
        info["allowed_senders"] = allowed
    slack._load_approval_thread = AsyncMock(return_value=info)
    slack._make_slack_request = AsyncMock(
        return_value={"ok": True, "messages": [{"text": "Approval Required"}] + messages}
    )
    return await slack.check_approval_response({"approval_id": "a-1"})


@pytest.mark.asyncio
async def test_a_reply_from_outside_the_allowlist_resolves_nothing(slack):
    result = await _check(slack, ["UOWNER"], [{"text": "approve", "user": "UBYSTANDER"}])
    assert result["found"] is False and result["decision"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("allowed", [None, [], [""], "UOWNER", [7]])
async def test_an_empty_or_malformed_allowlist_admits_nobody(slack, allowed):
    result = await _check(slack, allowed, [{"text": "approve", "user": "UOWNER"}])
    assert result["found"] is False


@pytest.mark.asyncio
async def test_an_allowed_sender_still_resolves_after_a_bystander(slack):
    msgs = [{"text": "reject", "user": "UBYSTANDER"}, {"text": "approve", "user": "UOWNER"}]
    result = await _check(slack, ["UOWNER"], msgs)
    assert result == {"found": True, "decision": "approved", "decided_by": "UOWNER"}


@pytest.mark.asyncio
async def test_identity_comes_from_the_user_field_not_the_text(slack):
    result = await _check(slack, ["UOWNER"], [{"text": "approve UOWNER", "user": "UBYSTANDER"}])
    assert result["found"] is False
    assert (await _check(slack, ["UOWNER"], [{"text": "approve"}]))["found"] is False


@pytest.mark.asyncio
async def test_request_approval_records_the_allowed_senders(slack):
    slack._make_slack_request = AsyncMock(return_value={"ok": True, "ts": "1.0"})
    slack._store_approval_thread = AsyncMock(return_value=True)
    base = {"channel": "C1", "approval_id": "a-1", "title": "t", "description": "d"}
    await slack.request_approval({**base, "allowed_senders": ["UOWNER", "", 3]})
    slack._store_approval_thread.assert_awaited_once_with("a-1", "C1", "1.0", ("UOWNER",))
