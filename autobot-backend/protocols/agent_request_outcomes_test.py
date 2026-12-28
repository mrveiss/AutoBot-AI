# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``send_agent_request`` tells a result, a silent peer and a failed peer apart (#23270)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from agents.base_agent import BaseAgent
from protocols import agent_communication
from protocols.agent_communication import (
    MessageType,
    send_agent_request,
)
from protocols.agent_request_error import AgentRequestError


@pytest.mark.asyncio
async def test_a_result_is_returned_as_its_content(peers, reply):
    async def ok(message):
        return reply(MessageType.RESPONSE, {"ok": True})

    peers.register_message_handler(MessageType.REQUEST, ok)

    assert await send_agent_request("agent_a", "agent_b", "q", timeout=5) == {"ok": True}


@pytest.mark.asyncio
async def test_a_handler_error_reply_raises_a_typed_error_carrying_the_detail(peers, reply, error_content):
    async def fail(message):
        return reply(MessageType.ERROR, error_content)

    peers.register_message_handler(MessageType.REQUEST, fail)

    with pytest.raises(AgentRequestError) as raised:
        await send_agent_request("agent_a", "agent_b", "q", timeout=5)

    assert raised.value.detail == error_content and raised.value.recipient_id == "agent_b"


@pytest.mark.asyncio
async def test_a_timeout_returns_none_not_an_error(peers):
    release = asyncio.Event()

    async def never(message):
        await release.wait()

    peers.register_message_handler(MessageType.REQUEST, never)
    try:
        assert await send_agent_request("agent_a", "agent_b", "q", timeout=0.2) is None
    finally:
        release.set()


@pytest.mark.asyncio
async def test_an_unreachable_peer_and_an_unregistered_sender_return_none(peers):
    assert await send_agent_request("agent_a", "agent_ghost", "q", timeout=0.2) is None
    assert await send_agent_request("agent_unknown", "agent_b", "q", timeout=0.2) is None


@pytest.mark.asyncio
async def test_send_message_to_agent_passes_the_failed_peer_through_but_still_swallows_other_errors(error_content):
    caller = SimpleNamespace(communication_protocol=object(), agent_id="agent_a")
    failing = AgentRequestError("agent_b", error_content)

    with patch.object(agent_communication, "send_agent_request", side_effect=failing):
        with pytest.raises(AgentRequestError):
            await BaseAgent.send_message_to_agent(caller, "agent_b", "q")
    with patch.object(agent_communication, "send_agent_request", side_effect=RuntimeError("boom")):
        assert await BaseAgent.send_message_to_agent(caller, "agent_b", "q") is None
