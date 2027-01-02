# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every form of chat session id that is accepted, each with its near misses (#24479)."""

import pytest
from fastapi import HTTPException

from api.chat_shared_links import create_shared_link, list_shared_links, revoke_shared_link
from utils.chat_utils import generate_chat_session_id, validate_chat_session_id

_UUID = "0e8c8859-4af5-40a8-a73e-c1c41bd8aad1"


@pytest.mark.parametrize(
    "session_id",
    [
        _UUID,
        _UUID.upper(),
        _UUID.replace("-", ""),
        f"{_UUID}-imported-123",
        f"{_UUID}_terminal",
        "chat-1767225600000-0e8c8859",
        "telegram_123456789",
        "telegram_-1001234567890",
        "whatsapp_14155551234",
        f"eval-trajectory_1-{_UUID.replace('-', '')}",
        f"acp-{_UUID}",
        "session_1767225600",
        "chat_0e8c8859",
        "test_conv",
        "a" * 255,
    ],
)
def test_accepted(session_id):
    assert validate_chat_session_id(session_id) is True


def test_a_newly_made_id_is_accepted():
    assert validate_chat_session_id(generate_chat_session_id()) is True


@pytest.mark.parametrize(
    "session_id",
    [
        "",
        None,
        "a" * 256,
        f"{_UUID}\n",
        "test_conv\n",
        f" {_UUID}",
        f"{{{_UUID}}}",
        f"urn:uuid:{_UUID}",
        f"{_UUID}-imported 123",
        f"{_UUID}-imported.123",
        f"{_UUID}:terminal",
        "chat-1767225600000-0e8c8859\n",
        "telegram_123 456",
        "whatsapp_+14155551234",
        "test conv",
        "tést",
    ],
)
def test_refused(session_id):
    assert validate_chat_session_id(session_id) is False


@pytest.mark.parametrize(
    "route, extra",
    [
        (create_shared_link, {"body": None, "db": None}),
        (revoke_shared_link, {"token": "t", "db": None}),
        (list_shared_links, {"db": None}),
    ],
)
async def test_a_shared_link_route_answers_400_for_a_refused_id(route, extra):
    with pytest.raises(HTTPException) as refused:
        await route(session_id="test conv", request=None, current_user={"user_id": "user"}, **extra)

    assert refused.value.status_code == 400
