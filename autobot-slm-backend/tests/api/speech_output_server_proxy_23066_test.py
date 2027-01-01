# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23066: the speech server that speaks is read through the SLM by who may change it, and by nobody else."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from api import voice_proxy
from autobot_shared.auth import slm_action
from autobot_shared.auth.jwt_core import decode_jwt
from services import speech_action_permission as permission

_SECRET = "a-test-signing-secret-of-enough-length"  # pragma: allowlist secret
_SESSION = {"sub": "ada", "admin": True}


class _Request:
    method, headers = "GET", {}

    async def body(self) -> bytes:
        return b""


@pytest.mark.asyncio
async def test_the_address_is_asked_for_only_by_who_may_change_it(monkeypatch):
    account = SimpleNamespace(is_platform_admin=True, is_active=True, deleted_at=None)
    forwarded = AsyncMock(return_value="answered")
    monkeypatch.setattr(voice_proxy, "forward_to_main_backend", forwarded)
    monkeypatch.setattr(permission, "_slm_account", AsyncMock(return_value=account))
    monkeypatch.setattr(permission, "settings", SimpleNamespace(secret_key=_SECRET))

    await voice_proxy.speech_output_server_read(_Request(), _SESSION)

    token = forwarded.await_args.kwargs["extra_headers"][slm_action.SLM_ACTION_HEADER]
    assert decode_jwt(token, secret=_SECRET)["act"] == slm_action.SPEECH_OUTPUT_SERVER_READ
    assert forwarded.await_args.args[1] == "voice/speech-setup/output-server"

    account.is_platform_admin = False
    with pytest.raises(HTTPException) as refused:
        await voice_proxy.speech_output_server_read(_Request(), _SESSION)
    assert refused.value.status_code == 403
    assert forwarded.await_count == 1
