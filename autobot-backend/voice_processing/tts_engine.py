# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Text-to-Speech Engine

Handles text-to-speech synthesis for voice responses.
Extracted from voice_processing_system.py as part of Issue #381 god class refactoring.
"""

import asyncio

from autobot_shared.logging_manager import get_logger
from services.offline_speech import get_offline_speech_engine
from task_execution_tracker import get_task_tracker
from voice_processing.models import SpeechSynthesisRequest

logger = get_logger(__name__)


class TextToSpeechEngine:
    """Offline synthesis for voice responses, through the one offline engine (#23678)."""

    def __init__(self):
        """Initialize with default voice settings."""
        self.tts_engine = get_offline_speech_engine()
        self.voice_settings = {"rate": 150, "volume": 0.8, "voice_id": "default"}

    @property
    def available(self) -> bool:
        """Whether the offline engine works on this host."""
        return self.tts_engine.available

    async def synthesize_speech(self, request: SpeechSynthesisRequest) -> bytes:
        """Convert text to WAV audio; b"" when it cannot."""

        async with get_task_tracker().track_task(
            "Speech Synthesis",
            f"Converting text to speech: {request.text[:50]}...",
            agent_type="voice_processing",
            priority=request.priority,
            inputs={
                "text_length": len(request.text),
                "output_format": request.output_format,
            },
        ) as task_context:
            audio_data = await self._synthesize(request)
            task_context.set_outputs(
                {"audio_size": len(audio_data), "format": request.output_format, "success": len(audio_data) > 0}
            )
            return audio_data

    async def _synthesize(self, request: SpeechSynthesisRequest) -> bytes:
        """WAV from the offline engine with the request's rate and volume over the defaults."""
        if request.output_format.lower() != "wav":
            logger.warning("Default audio format not implemented")
            return b""
        settings = {**self.voice_settings, **request.voice_settings}
        try:
            return await asyncio.to_thread(
                self.tts_engine.synthesize_wav, request.text, settings["rate"], settings["volume"]
            )
        except Exception as e:
            logger.error("Speech synthesis failed: %s", e)
            return b""
