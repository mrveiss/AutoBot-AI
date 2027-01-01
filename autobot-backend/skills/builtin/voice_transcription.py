# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Voice Transcription Skill (Issue #731)

Transcribe audio, or the audio track of a video, from a file of the file manager (#14483).

The work is the base's, asked for through the ``skill.transcribe_file`` connection point: the recogniser the
administrator chose on the SLM, and the transcriber's background run for a long recording. The skill has no
model or language setting of its own; a caller may name the language.
"""

from typing import Any, Dict

from module_connections import SKILL_TRANSCRIBE_FILE, connections
from skills.base_skill import BaseSkill, SkillManifest

_MEDIA_TYPES = {"transcribe_audio": "audio", "transcribe_video": "video"}


class VoiceTranscriptionSkill(BaseSkill):
    """Transcribe an audio or video file to text."""

    @staticmethod
    def get_manifest() -> SkillManifest:
        """Return voice transcription manifest."""
        return SkillManifest(
            name="voice-transcription",
            version="2.0.0",
            description=(
                "Transcribe an audio file, or a video file's audio track, from the file manager (file_path; "
                "language optional). A long recording is queued in the transcriber. Nothing emits the "
                "audio_received or video_received events yet, so it runs only when called."
            ),
            author="mrveiss",
            category="audio",
            dependencies=[],
            tools=["transcribe_audio", "transcribe_video"],
            triggers=["audio_received", "video_received"],
            tags=["audio", "transcription", "whisper", "speech-to-text"],
        )

    def get_trigger_actions(self) -> Dict[str, str]:
        """Bind each declared trigger to the action that handles it (#14406)."""
        return {
            "audio_received": "transcribe_audio",
            "video_received": "transcribe_video",
        }

    async def execute(self, action: str, params: Dict[str, Any]) -> Dict[str, Any]:
        """Execute a transcription action."""
        media_type = _MEDIA_TYPES.get(action)
        if media_type is None:
            return {"success": False, "error": f"Unknown action: {action}"}
        file_path = params.get("file_path")
        if not isinstance(file_path, str) or not file_path:
            return {"success": False, "error": "file_path is required"}
        transcribe = connections.provider(SKILL_TRANSCRIBE_FILE)
        if transcribe is None:
            return {"success": False, "error": "Transcription is not available on this installation"}
        result = await transcribe(file_path, params.get("language"))
        return {**result, "media_type": media_type}
