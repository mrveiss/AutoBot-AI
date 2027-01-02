# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The "try this voice" request reaches ``POST /voice/clone-voice`` in the form the screen sends it (#23397)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.voice import router
from auth_middleware import check_admin_permission, get_current_user


def test_the_screens_form_reaches_the_worker_call_and_returns_audio():
    app = FastAPI()
    app.include_router(router, prefix="/api/voice")
    app.dependency_overrides[check_admin_permission] = lambda: True
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "u-7", "role": "admin"}
    app.state.security_layer = MagicMock()
    tts = MagicMock(clone_voice=AsyncMock(return_value=b"RIFF....WAVE"))
    converted = patch("media.audio.reference_wav.to_reference_wav", AsyncMock(return_value=b"wav"))

    with patch("services.speech_output.resolve_tts_provider", return_value=tts), converted:
        response = TestClient(app).post(
            "/api/voice/clone-voice",
            data={"text": "Hello there", "consent_self": "false", "consent_speaker": "Ada Lovelace"},
            files={"reference_audio": ("sample.wav", b"RIFF", "audio/wav")},
        )

    assert response.status_code == 200 and response.headers["content-type"] == "audio/wav"
    tts.clone_voice.assert_awaited_once_with("Hello there", b"wav")
