# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An approval question goes out through the Gateway, with no secret on it (#24407)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import services.gateway.gateway as gateway_module
import services.remote_approval_routing as routing_module
from services.gateway.types import ChannelType, GatewayMessageType
from services.remote_approval_routing import SLACK_PLATFORM, RemoteTarget
from services.remote_approval_sender import mirror_approval_request

KEY = "AKIA" + "A" * 16


def _gateway(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    send = AsyncMock(return_value=True)
    session = SimpleNamespace(channel=ChannelType.TELEGRAM)
    gateway = SimpleNamespace(
        session_manager=SimpleNamespace(get_session=AsyncMock(return_value=session)), send_message=send
    )
    monkeypatch.setattr(gateway_module, "get_gateway", AsyncMock(return_value=gateway))
    store = SimpleNamespace(record_delivery=AsyncMock(return_value=True), forget=AsyncMock())
    monkeypatch.setattr(routing_module, "RemoteApprovalStore", lambda: store)
    return send


def _routed_to(platform: str) -> SimpleNamespace:
    target = RemoteTarget(platform=platform, channel_id="gw-1", allowed_senders=("u1",))
    return SimpleNamespace(target_for=AsyncMock(return_value=target))


async def _mirror(platform: str) -> bool:
    body = f"Approval required: `deploy --key {KEY}`"
    return await mirror_approval_request(
        session_id="chat-1", approval_id="term-1", body=body, routing=_routed_to(platform)
    )


@pytest.mark.asyncio
async def test_the_question_is_delivered_without_the_secret(monkeypatch) -> None:
    send = _gateway(monkeypatch)

    assert await _mirror("telegram") is True

    message = send.await_args.args[0]
    assert message.message_type is GatewayMessageType.AGENT_TEXT
    assert KEY not in message.content
    assert "[ab:term-1]" in message.content


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", [SLACK_PLATFORM, "discord"], ids=["slack-has-its-own-path", "wrong-channel"])
async def test_nothing_is_sent_through_the_gateway_for_another_route(monkeypatch, platform: str) -> None:
    send = _gateway(monkeypatch)

    assert await _mirror(platform) is False

    send.assert_not_awaited()
