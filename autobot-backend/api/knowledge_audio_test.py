# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Both audio ingest routes check ``whisper_model`` against the shared sizes (#18014, #23209, #23678)."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from api.knowledge import upload_audio_file
from api.knowledge_audio import audio_ingest_message, audio_ingest_result, fetch_transcript
from api.schemas_knowledge_audio import AudioIngestRequest
from autobot_shared.ssot_hf_models import SPEECH_TO_TEXT_SIZE
from knowledge.connectors.audio_connector import SpeechModelUnavailableError
from knowledge.schemas import AudioIngestResponse
from media.audio.recording_energy import UnmeasurableAudioError

_URL = "https://media.example.com/talk.mp3"
_UNKNOWN = "../models/evil.pt"


def test_the_url_route_refuses_an_unknown_size():
    with pytest.raises(ValidationError):
        AudioIngestRequest(url=_URL, whisper_model=_UNKNOWN)


def test_the_url_route_defaults_to_the_pinned_size():
    assert AudioIngestRequest(url=_URL).whisper_model == SPEECH_TO_TEXT_SIZE


@pytest.mark.asyncio
async def test_the_upload_route_answers_400_to_the_size_the_url_route_refuses():
    upload = MagicMock(filename="talk.mp3")
    upload.read = AsyncMock(return_value=b"\xff\xfb\x90\x00" + bytes(16))
    request = MagicMock()
    request.form = AsyncMock(return_value={"file": upload, "whisper_model": _UNKNOWN})
    with patch("api.knowledge.get_or_create_knowledge_base", AsyncMock(return_value=MagicMock())):
        with pytest.raises(HTTPException) as refused:
            await upload_audio_file(admin_check=True, req=request)
    assert refused.value.status_code == 400


def test_the_message_names_the_model_that_transcribed():
    assert audio_ingest_message(SPEECH_TO_TEXT_SIZE, 3) == (
        f"Audio transcribed with Whisper {SPEECH_TO_TEXT_SIZE}, and indexed (3 words)"
    )
    assert "requested size large is not available" in audio_ingest_message("large", 3)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "status"),
    [
        (UnmeasurableAudioError("/srv/internal/path"), 422),
        (SpeechModelUnavailableError("/srv/internal/path"), 503),
        (asyncio.TimeoutError("/srv/internal/path"), 504),
    ],
)
async def test_each_transcription_failure_has_its_own_status_and_no_internal_text(failure, status):
    connector = MagicMock(fetch_content=AsyncMock(side_effect=failure))
    with pytest.raises(HTTPException) as refused:
        await fetch_transcript(connector, "id")
    assert refused.value.status_code == status
    assert "internal" not in refused.value.detail


def test_stretches_without_speech_reach_the_response_without_changing_the_published_schema():
    fields = audio_ingest_result(SPEECH_TO_TEXT_SIZE, 3, {"no_speech": "12:30-13:00"})
    assert fields["message"].endswith("No speech found in 12:30-13:00")
    assert AudioIngestResponse(**fields).model_dump()["no_speech"] == "12:30-13:00"
    assert "no_speech" not in AudioIngestResponse.model_json_schema()["properties"]
