# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#17494: a Slack thread reply approves only on the explicit word, refuses on any negation.

The thread has no sender allowlist, so a bystander's casual "ok" must never resolve an
approval. Each test fails if the strict rule is reverted to "anything the parser reads
as a yes".
"""

from unittest.mock import AsyncMock

import pytest

from autobot_shared.fake_credentials import slack_bot_token
from integrations.base import IntegrationConfig
from integrations.slack_integration import SlackNotificationIntegration


@pytest.fixture
def slack_integration():
    return SlackNotificationIntegration(
        IntegrationConfig(name="slack", provider="slack", token=slack_bot_token(), base_url="https://slack.com/api")
    )


async def _reply(slack_integration, text):
    slack_integration._load_approval_thread = AsyncMock(
        return_value={"channel": "C67890", "thread_ts": "1234567890.0", "allowed_senders": ["U1"]}
    )
    slack_integration._make_slack_request = AsyncMock(
        return_value={"ok": True, "messages": [{"text": "Approval Required"}, {"text": text, "user": "U1"}]}
    )
    return await slack_integration.check_approval_response({"approval_id": "approval-1"})


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["ok", "👍", "lgtm", "yes", "ok thanks", "go", "approve it please", "✅"])
async def test_a_casual_affirmative_stays_pending(slack_integration, reply):
    result = await _reply(slack_integration, reply)
    assert result["found"] is False and result["decision"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["approve", "Approved.", "APPROVE", "approved!", "approve!!!", "Ａｐｐｒｏｖｅ"])
async def test_the_explicit_word_approves(slack_integration, reply):
    result = await _reply(slack_integration, reply)
    assert result["decision"] == "approved" and result["decided_by"] == "U1"


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["don't approve", "no", "reject", "rejected", "do not approve", "not approved", "👎"])
async def test_a_negation_or_refusal_rejects(slack_integration, reply):
    assert (await _reply(slack_integration, reply))["decision"] == "rejected"


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["ok but wait", "lgtm?", "maybe approve", "approve unless it fails"])
async def test_a_hedged_reply_never_approves(slack_integration, reply):
    assert (await _reply(slack_integration, reply))["decision"] != "approved"
