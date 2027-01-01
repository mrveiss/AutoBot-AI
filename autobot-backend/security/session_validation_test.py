# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Which chat session ids ``utils.chat_utils.validate_chat_session_id`` accepts and refuses."""

import pytest

from utils.chat_utils import validate_chat_session_id


@pytest.mark.parametrize(
    "session_id",
    [
        "0e8c8859-4af5-40a8-a73e-c1c41bd8aad1",
        "550e8400-e29b-41d4-a716-446655440000",
        "0e8c8859-4af5-40a8-a73e-c1c41bd8aad1-imported-123",
        "550e8400-e29b-41d4-a716-446655440000-backup",
        "test_conv",
        "my_session",
        "session-123",
        "test123",
        "MySession_01",
        "a" * 255,
    ],
)
def test_accepted(session_id):
    assert validate_chat_session_id(session_id) is True


@pytest.mark.parametrize(
    "session_id",
    [
        "",
        None,
        "a" * 256,
        "../etc/passwd",
        "/etc/passwd",
        "session\\test",
        "test\0session",
        "test session",
        "test@session",
        "test#session",
        "test$session",
        "test%session",
        # A path part after a valid UUID prefix is still refused.
        "550e8400-e29b-41d4-a716-446655440000-../x",
    ],
)
def test_refused(session_id):
    assert validate_chat_session_id(session_id) is False
