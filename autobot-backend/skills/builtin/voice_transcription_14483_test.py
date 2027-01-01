# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The voice transcription skill asks the base to transcribe and declares only what it does (#14483)."""

from unittest.mock import AsyncMock, patch

import pytest

from module_connections import SKILL_TRANSCRIBE_FILE, connections
from skills.builtin.voice_transcription import VoiceTranscriptionSkill  # nosemgrep: skill-no-sibling-import
from voice_processing import skill_transcription  # nosemgrep: extension-no-core-internals -- the provider itself


def test_the_point_is_filled_by_the_speech_package() -> None:
    assert connections.require(SKILL_TRANSCRIBE_FILE) is skill_transcription.transcribe_for_caller


def test_the_manifest_keeps_its_triggers_and_has_no_settings_of_its_own() -> None:
    manifest = VoiceTranscriptionSkill.get_manifest()

    assert manifest.config == {}
    assert manifest.triggers == ["audio_received", "video_received"]
    assert "Nothing emits" in manifest.description


@pytest.mark.asyncio
@pytest.mark.parametrize("action, media", [("transcribe_audio", "audio"), ("transcribe_video", "video")])
async def test_each_action_asks_the_base_with_the_callers_language(action: str, media: str) -> None:
    provider = AsyncMock(return_value={"success": True, "text": "words"})
    with patch.object(skill_transcription, "transcribe_for_caller", provider):
        answer = await VoiceTranscriptionSkill().execute(action, {"file_path": "a.wav", "language": "lv"})

    provider.assert_awaited_once_with("a.wav", "lv")
    assert answer == {"success": True, "text": "words", "media_type": media}


@pytest.mark.asyncio
@pytest.mark.parametrize("params", [{}, {"file_path": ""}, {"file_path": 3}])
async def test_a_call_without_a_path_asks_for_nothing(params: dict) -> None:
    provider = AsyncMock()
    with patch.object(skill_transcription, "transcribe_for_caller", provider):
        answer = await VoiceTranscriptionSkill().execute("transcribe_audio", params)

    assert answer == {"success": False, "error": "file_path is required"}
    provider.assert_not_awaited()


@pytest.mark.asyncio
async def test_without_the_speech_package_the_skill_says_so() -> None:
    with patch.object(connections, "provider", return_value=None):
        answer = await VoiceTranscriptionSkill().execute("transcribe_audio", {"file_path": "a.wav"})

    assert answer["success"] is False
