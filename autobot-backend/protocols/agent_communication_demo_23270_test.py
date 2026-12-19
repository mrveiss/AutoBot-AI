# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The manual demo survives a peer whose handler answers with an error (#23270 AC3)."""

from unittest.mock import patch

import pytest
import pytest_asyncio

from protocols import agent_communication
from protocols.agent_communication import (
    AgentCommunicationManager,
    AgentIdentity,
    MessageHeader,
    MessagePayload,
    MessageType,
    StandardMessage,
)
from protocols.agent_communication_demo import request_peer

_ERROR = {"error": "Communication request failed", "error_type": "ValueError"}


def _reply(message_type: MessageType, content) -> StandardMessage:
    return StandardMessage(header=MessageHeader(message_type=message_type), payload=MessagePayload(content=content))


@pytest_asyncio.fixture
async def peers():
    """agent_a asks agent_b; yields agent_b's protocol so the test sets its handler."""
    manager = AgentCommunicationManager()
    for agent_id in ("agent_a", "agent_b"):
        protocol = await manager.register_agent(AgentIdentity(agent_id=agent_id, agent_type="t"), [{"type": "direct"}])
    with patch.object(agent_communication, "get_communication_manager", lambda: manager):
        yield protocol
    await manager.shutdown_all()


@pytest.mark.asyncio
async def test_a_handler_error_reply_is_logged_and_the_demo_gets_none(peers):
    async def failing(_message):
        return _reply(MessageType.ERROR, _ERROR)

    peers.register_message_handler(MessageType.REQUEST, failing)
    with patch("protocols.agent_communication_demo.logger") as log:
        assert await request_peer("agent_a", "agent_b", {"q": 1}) is None
    log.error.assert_called_once()
    assert log.error.call_args.args[1:] == ("agent_b", _ERROR)


@pytest.mark.asyncio
async def test_a_result_reply_is_returned_unchanged(peers):
    async def ok(_message):
        return _reply(MessageType.RESPONSE, {"response": "hi"})

    peers.register_message_handler(MessageType.REQUEST, ok)
    assert await request_peer("agent_a", "agent_b", {"q": 1}) == {"response": "hi"}
