# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Offline Vosk recognition as a speech provider, moved from ``VoiceInterface`` (#23678)."""

import asyncio
import json
import os
from typing import Any, List, Optional

import numpy as np

from autobot_shared.audio_params import STT_SAMPLE_RATE
from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config
from media.audio.decode import decode_audio_bytes
from voice_processing.providers import (
    ProviderUnavailable,
    SpeechProvider,
    TranscriptSegment,
    failures_as_provider_failed,
)

logger = get_logger(__name__)

#: Bytes of 16-bit PCM handed to the recogniser per step.
_BLOCK_BYTES = 16000
#: Vosk reports no utterance confidence; the value the server microphone path used to imply.
_VOSK_CONFIDENCE = 0.7


class VoskProvider(SpeechProvider):
    """Local speech recognition with a downloaded Vosk model; one model serves one language."""

    is_external = False

    def __init__(self, model_path: Optional[str] = None, language: str = "en"):
        """*model_path* defaults to ``AUTOBOT_VOSK_MODEL_PATH``; *language* is the model's language."""
        self.model_path = model_path or config.vosk_model_path
        self.language = language
        self._model: Any | None = None

    @property
    def max_audio_seconds(self) -> float:
        """The recogniser is handed decoded samples, so a file it takes whole is no longer than may be decoded."""
        return float(env("AUTOBOT_AUDIO_DECODE_MAX_SECONDS"))

    def is_available(self) -> bool:
        """True when the vosk package imports and the model directory exists."""
        try:
            import vosk  # noqa: F401
        except ImportError:
            return False
        return bool(self.model_path) and os.path.isdir(self.model_path)

    async def transcribe(self, audio_path: str, language: Optional[str] = None) -> List[TranscriptSegment]:
        """Transcribe a PCM WAV file; [] means no speech."""
        if not self.is_available():
            raise ProviderUnavailable("Vosk: the package or the model is missing")
        with failures_as_provider_failed(self.provider_name):
            text = await asyncio.to_thread(self._recognize, audio_path)
        if not text:
            return []
        return [TranscriptSegment(text, 0.0, 0.0, _VOSK_CONFIDENCE, language=language or self.language)]

    def _recognize(self, audio_path: str) -> str:
        from vosk import KaldiRecognizer, Model

        if self._model is None:
            logger.info("Loading Vosk model from %s", self.model_path)
            self._model = Model(self.model_path)
        with open(audio_path, "rb") as fh:
            samples = decode_audio_bytes(fh.read())
        pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2").tobytes()
        recognizer = KaldiRecognizer(self._model, STT_SAMPLE_RATE)
        parts = []
        for start in range(0, len(pcm), _BLOCK_BYTES):
            if recognizer.AcceptWaveform(pcm[start : start + _BLOCK_BYTES]):
                parts.append(json.loads(recognizer.Result()).get("text", ""))
        parts.append(json.loads(recognizer.FinalResult()).get("text", ""))
        return " ".join(part.strip() for part in parts if part.strip())

    @property
    def provider_name(self) -> str:
        return "Vosk (local)"

    @property
    def supported_languages(self) -> List[str]:
        return [self.language]
