# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Fixtures shared by the peer-request tests (#23270): two registered agents, reply builder, error payload."""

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


@pytest.fixture
def error_content() -> dict:
    """The payload a failed handler's ERROR reply carries."""
    return {"error": "Communication request failed", "error_type": "ValueError"}


@pytest.fixture
def reply():
    """Build a reply message of the given type and content."""

    def build(message_type: MessageType, content) -> StandardMessage:
        return StandardMessage(header=MessageHeader(message_type=message_type), payload=MessagePayload(content=content))

    return build


@pytest_asyncio.fixture
async def peers():
    """agent_a asks agent_b; the test sets agent_b's handler. Yields agent_b's protocol."""
    manager = AgentCommunicationManager()
    for agent_id in ("agent_a", "agent_b"):
        protocol = await manager.register_agent(AgentIdentity(agent_id=agent_id, agent_type="t"), [{"type": "direct"}])
    with patch.object(agent_communication, "get_communication_manager", lambda: manager):
        yield protocol
    await manager.shutdown_all()
