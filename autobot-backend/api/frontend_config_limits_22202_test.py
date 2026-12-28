# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The message box gets its file limit from /api/frontend-config, on the normal and on the fallback answer (#22202)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from api import conversation_file_upload, frontend_config
from autobot_shared.env_registry import REGISTRY
from conversation_file_manager import ConversationFileManager

_MANAGER = SimpleNamespace(get_backend_config=lambda: {}, get_config_section=lambda _name: {})


def _normal() -> dict:
    return {}


def _broken() -> dict:
    raise RuntimeError("no configuration")


@pytest.mark.parametrize("full_config", [_normal, _broken], ids=["normal", "fallback"])
@pytest.mark.parametrize("read, stored, limit", [(10, 50, 10), (50, 20, 20)])
async def test_both_answers_carry_the_smaller_of_the_two_limits(monkeypatch, full_config, read, stored, limit):
    monkeypatch.setattr(frontend_config.ConfigService, "get_full_config", staticmethod(full_config))
    monkeypatch.setattr("config.config_manager", _MANAGER)
    monkeypatch.setattr(frontend_config.chat_limits, "ATTACHMENT_MAX_FILE_BYTES", read)
    monkeypatch.setattr(frontend_config, "MAX_FILE_BYTES", stored)

    answer = await frontend_config.get_frontend_config()

    assert answer["limits"] == {"chat_attachment_max_bytes": limit}


def test_the_upload_route_and_the_manager_read_the_one_setting():
    default = REGISTRY["AUTOBOT_CONVERSATION_FILE_MAX_BYTES"].default
    assert conversation_file_upload.MAX_FILE_SIZE == ConversationFileManager.MAX_FILE_SIZE == default
