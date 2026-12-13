# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``VoiceProcessingSystem.synthesize_response`` goes through the canonical TTS client (#17783)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from voice_processing.system import VoiceProcessingSystem


def _system() -> tuple[VoiceProcessingSystem, MagicMock]:
    system = VoiceProcessingSystem.__new__(VoiceProcessingSystem)
    system.tts_engine = MagicMock()
    system.tts_engine.synthesize_speech = AsyncMock(return_value=b"OFFLINE")
    return system, system.tts_engine


@pytest.mark.asyncio
async def test_the_worker_answers_and_the_offline_engine_is_not_touched() -> None:
    system, offline = _system()
    client = MagicMock()
    client.synthesize = AsyncMock(return_value=b"WORKER")
    with patch("services.tts_client.get_tts_client", return_value=client):
        assert await system.synthesize_response("hi", {"voice_id": "alba"}) == b"WORKER"
    client.synthesize.assert_awaited_once_with("hi", voice_id="alba")
    offline.synthesize_speech.assert_not_called()


@pytest.mark.asyncio
async def test_contrast_an_unreachable_worker_falls_back_to_the_offline_engine() -> None:
    system, offline = _system()
    client = MagicMock()
    client.synthesize = AsyncMock(side_effect=RuntimeError("TTS worker error 503"))
    with patch("services.tts_client.get_tts_client", return_value=client):
        assert await system.synthesize_response("hi") == b"OFFLINE"
    request = offline.synthesize_speech.call_args.args[0]
    assert (request.text, request.output_format) == ("hi", "wav")
