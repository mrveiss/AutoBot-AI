# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the notification channels log about a delivery: never a whole address (#23989)."""

import logging
import smtplib
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest

from services import notification_service as ns
from services.gateway.egress_governor import EgressVerdict

_TOKEN = "hunter2-Correct-Horse"
_URL = f"https://hooks.example.invalid/{_TOKEN}"


@pytest.fixture(autouse=True)
def _allowed(caplog):
    verdict = EgressVerdict(allowed=True, reason="ok", rule="audit-only")
    with (
        caplog.at_level(logging.INFO, logger=ns.logger.name),
        patch.object(ns.egress_governor, "evaluate", new=AsyncMock(return_value=verdict)),
    ):
        yield


def _answering(status: int) -> MagicMock:
    refusal = aiohttp.ClientError(f"{status}, url={_URL!r}")
    response = MagicMock(status=status, text=AsyncMock(return_value=f"no such hook: {_URL}"))
    response.raise_for_status.side_effect = refusal if status >= 400 else None
    answered = MagicMock(__aenter__=AsyncMock(return_value=response), __aexit__=AsyncMock(return_value=False))
    return MagicMock(tracked_request=MagicMock(return_value=answered))


@pytest.mark.asyncio
async def test_a_refused_webhook_is_logged_by_host_and_status(caplog):
    with (
        patch("autobot_shared.http_client.get_http_client", return_value=_answering(404)),
        pytest.raises(aiohttp.ClientError),
    ):
        await ns.NotificationService()._send_webhook(_URL, {"t": 1})

    assert "hooks.example.invalid returned HTTP 404" in caplog.text
    assert _TOKEN not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, smtplib.SMTPException("jane.doe"), ConnectionRefusedError(111, "jane.doe")])
async def test_an_email_is_logged_with_a_shortened_address(caplog, failure):
    server = MagicMock()
    server.__enter__.return_value = server
    server.sendmail.side_effect = failure
    with (
        patch("services.provider_key_vault.resolve_provider_key", return_value=""),
        patch.object(ns.smtplib, "SMTP", return_value=server),
    ):
        sending = ns.NotificationService()._send_email("jane.doe@example.invalid", "subject", "body")
        if failure is None:
            await sending
        else:
            with pytest.raises(type(failure)):
                await sending

    assert "j***@example.invalid" in caplog.text
    assert "jane.doe" not in caplog.text
