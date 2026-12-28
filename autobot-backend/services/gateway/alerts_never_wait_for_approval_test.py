# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An alert is recorded and never waits for an approval (#14537).

The notice that an approval is needed cannot itself wait for one. With the approval setting armed
and nobody there to approve, every other send is refused; these must still go out, on each channel.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import services.gateway.egress_governor as governor_module
from services.gateway.egress_governor import EgressGovernor
from services.notification_service import (
    NotificationChannel,
    NotificationConfig,
    NotificationEvent,
    NotificationService,
)
from services.telegram_bot_service import TelegramBotService

_OUTSIDE = [channel for channel in NotificationChannel if channel is not NotificationChannel.IN_APP]


@pytest.fixture
def armed(monkeypatch):
    """The approval setting is on, no approver is registered; returns the audit sink."""
    governor, audit = EgressGovernor(), AsyncMock()
    monkeypatch.setattr(governor_module, "EGRESS_REQUIRE_APPROVAL", True)
    monkeypatch.setattr(governor_module, "get_audit_logger", AsyncMock(return_value=audit))
    monkeypatch.setattr("services.notification_service.egress_governor", governor)
    monkeypatch.setattr("services.telegram_bot_service.egress_governor", governor)
    return audit


def _http_client():
    """An HTTP client that answers every request with status 200."""
    client = MagicMock()
    client.tracked_request.return_value.__aenter__ = AsyncMock(return_value=AsyncMock(status=200))
    client.tracked_request.return_value.__aexit__ = AsyncMock(return_value=False)
    return client


@pytest.mark.asyncio
@pytest.mark.parametrize("event", [NotificationEvent.APPROVAL_NEEDED, NotificationEvent.SERVICE_FAILED])
@pytest.mark.parametrize("channel", _OUTSIDE)
async def test_an_alert_goes_out_although_nobody_can_approve_it(armed, channel, event) -> None:
    config = NotificationConfig(
        workflow_id="wf",
        channels={event.value: [channel.value]},
        email_recipients=["someone@example.invalid"],
        slack_webhook_url="https://slack.example.invalid/hook",
        webhook_url="https://hooks.example.invalid/hook",
        telegram_chat_id="42",
    )
    http = _http_client()
    bot = AsyncMock(return_value=TelegramBotService(bot_token="t"))
    with (
        patch("autobot_shared.http_client.get_http_client", return_value=http),
        patch("services.telegram_bot_service.get_http_client", return_value=http),
        patch.object(TelegramBotService, "from_redis", new=bot),
        patch("services.provider_key_vault.resolve_provider_key", return_value=""),
        patch("autobot_shared.tls.get_internal_tls_context"),
        patch("smtplib.SMTP") as smtp,
    ):
        await NotificationService().send(event, "wf", {"step_name": "deploy"}, config)

    assert smtp.called == (channel is NotificationChannel.EMAIL)
    assert http.tracked_request.called == (channel is not NotificationChannel.EMAIL)
    assert [call.kwargs["result"] for call in armed.log.await_args_list] == ["success"]


@pytest.mark.asyncio
async def test_the_same_setting_refuses_a_send_that_is_no_alert(armed) -> None:
    """Without this the test above would also pass with the setting switched off."""
    answer = await TelegramBotService(bot_token="t").send_message(chat_id="42", text="hello")
    assert answer["error"] == "egress_denied"
