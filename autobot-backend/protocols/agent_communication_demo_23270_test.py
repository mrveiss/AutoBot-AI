# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The manual demo survives a peer whose handler answers with an error (#23270 AC3)."""

from unittest.mock import patch

import pytest

from protocols.agent_communication import MessageType
from protocols.agent_communication_demo import request_peer


@pytest.mark.asyncio
async def test_a_handler_error_reply_is_logged_and_the_demo_gets_none(peers, reply, error_content):
    async def failing(_message):
        return reply(MessageType.ERROR, error_content)

    peers.register_message_handler(MessageType.REQUEST, failing)
    with patch("protocols.agent_communication_demo.logger") as log:
        assert await request_peer("agent_a", "agent_b", {"q": 1}) is None
    log.error.assert_called_once()
    logged = log.error.call_args.args
    assert "agent_b" in logged and error_content in logged


@pytest.mark.asyncio
async def test_a_result_reply_is_returned_unchanged(peers, reply):
    async def ok(_message):
        return reply(MessageType.RESPONSE, {"response": "hi"})

    peers.register_message_handler(MessageType.REQUEST, ok)
    assert await request_peer("agent_a", "agent_b", {"q": 1}) == {"response": "hi"}
