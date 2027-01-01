# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Text-to-Speech Engine

Handles text-to-speech synthesis for voice responses.
Extracted from voice_processing_system.py as part of Issue #381 god class refactoring.
It speaks through the chosen speech provider and no other (#17783, #23066).
"""

import asyncio
import math
import wave
from typing import Any, Dict

import aiohttp

from autobot_shared.audio_wav import scale_wav_volume
from autobot_shared.logging_manager import get_logger
from task_execution_tracker import get_task_tracker
from voice_processing.models import SpeechSynthesisRequest

logger = get_logger(__name__)


def _requested_volume(settings: Dict[str, Any]) -> float | None:
    """The ``volume`` setting as a gain clamped to the 0..1 range; None means leave audio as is.

    An absent, unparsable or non-finite value is None (logged), so a bad setting never fails or inverts a reply.
    """
    if "volume" not in settings:
        return None
    try:
        volume = float(settings["volume"])
    except (TypeError, ValueError, OverflowError):
        volume = math.nan
    if not math.isfinite(volume):
        logger.warning("Ignoring voice volume %r: not a finite number", settings["volume"])
        return None
    return min(1.0, max(0.0, volume))


async def _at_volume(audio: bytes, settings: Dict[str, Any]) -> bytes:
    """*audio* with the requested gain; b"" rather than audio louder than was asked for."""
    volume = _requested_volume(settings)
    if not audio or volume is None or volume == 1.0:
        return audio
    try:
        return await asyncio.to_thread(scale_wav_volume, audio, volume)
    except (ValueError, wave.Error, EOFError) as exc:
        logger.warning("The audio cannot take the volume setting: %s", exc)
        return b""


class TextToSpeechEngine:
    """Synthesis for voice responses, through the chosen speech provider."""

    def __init__(self):
        """Initialize with the voice settings of a provider that applies a rate."""
        self.voice_settings = {"rate": 150, "volume": 0.8, "voice_id": "default"}

    @property
    def available(self) -> bool:
        """Whether a speech provider is chosen and installed on this server. BLOCKING."""
        from services import speech_output  # noqa: PLC0415 -- keeps the speech entry off package import
        from services.tts_client import TTSWorkerUnavailable  # noqa: PLC0415

        try:
            return speech_output.resolve_tts_provider().installed()
        except TTSWorkerUnavailable:
            return False

    async def synthesize_speech(self, request: SpeechSynthesisRequest) -> bytes:
        """Convert text to WAV audio; b"" when it cannot. A refused request (bad reference, 4xx) propagates."""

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
        """WAV from the chosen provider; ``volume`` is applied to it as a gain."""
        from services import speech_output  # noqa: PLC0415 -- keeps the speech entry off package import
        from services.tts_client import TTSWorkerUnavailable  # noqa: PLC0415

        if request.output_format.lower() != "wav":
            logger.warning("Default audio format not implemented")
            return b""
        try:
            tts = await asyncio.to_thread(speech_output.resolve_tts_provider)
            settings = self._settings_for(tts, request.voice_settings)
            rate = {"rate": settings["rate"]} if tts.takes_rate else {}
            audio = await tts.synthesize(request.text, voice_id=settings.get("voice_id", ""), **rate)
        except (TTSWorkerUnavailable, OSError, asyncio.TimeoutError, aiohttp.ClientError) as exc:
            logger.warning("Speech synthesis failed: %s", exc)
            return b""
        return await _at_volume(audio, settings)

    def _settings_for(self, tts: Any, asked: Dict[str, Any]) -> Dict[str, Any]:
        """The settings *tts* is asked with: over the defaults where it applies a rate, as asked where it cannot."""
        if tts.takes_rate:
            return {**self.voice_settings, **asked}
        if "rate" in asked:  # the speech worker cannot change the speaking rate (#23136), and that is said
            logger.warning("The speech provider speaks without ['rate'] (#23136)")
        return asked
