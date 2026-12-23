# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The voice processing system's recognition step, taken from the speech provider registry (#23678).

The system keeps the engine's analysis (quality, noise, speech segments, silence filter); only the words come
from the registry, so which provider hears the audio is decided by the same rules as everywhere else.
"""

import asyncio
import os
import tempfile
import wave
from typing import Any, Dict

import numpy as np

from voice_processing.models import AudioInput
from voice_processing.speech_recognition import SpeechRecognitionEngine


def write_wav(audio_input: AudioInput, path: str) -> None:
    """*audio_input* as a WAV file: a WAV upload as it is, otherwise 16-bit PCM bytes or float samples."""
    data = audio_input.audio_data
    if isinstance(data, bytes) and data[:4] == b"RIFF":
        with open(path, "wb") as fh:
            fh.write(data)
        return
    channels = 1
    if isinstance(data, np.ndarray):
        data = (np.clip(data, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
    elif isinstance(data, bytes):
        channels = max(1, audio_input.channels)
    else:
        raise ValueError(f"Unsupported audio data type: {type(data)}")
    with wave.open(path, "wb") as out:
        out.setnchannels(channels)
        out.setsampwidth(2)
        out.setframerate(audio_input.sample_rate)
        out.writeframes(data)


class RegistryRecognitionEngine(SpeechRecognitionEngine):
    """:class:`SpeechRecognitionEngine` whose transcript comes from the provider registry."""

    async def _run_parallel_analysis(self, audio_input: AudioInput, language: str = "en") -> tuple:
        """Always transcribes: the registry does not depend on this engine's own recognizer."""
        return await asyncio.gather(
            self._analyze_audio_quality(audio_input),
            self._calculate_noise_level(audio_input),
            self._perform_speech_recognition(audio_input, language),
            self._detect_speech_segments(audio_input),
        )

    async def _perform_speech_recognition(self, audio_input: AudioInput, language: str = "en") -> Dict[str, Any]:
        """The registry's answer for *language*; raises when no provider can run."""
        # Imported here: the registry's providers import the engine this class extends.
        from voice_processing.providers import registry_init  # noqa: F401 -- registers the providers on import
        from voice_processing.providers import get_speech_provider_registry

        with tempfile.TemporaryDirectory() as work_dir:
            path = os.path.join(work_dir, "command.wav")
            await asyncio.to_thread(write_wav, audio_input, path)
            outcome = await get_speech_provider_registry().transcribe_with_fallback(path, language)
        spoken = [segment for segment in outcome.segments if segment.text]
        if not spoken:
            return {"transcription": "", "confidence": 0.0, "alternatives": [], "language": "unknown"}
        return {
            "transcription": " ".join(segment.text for segment in spoken).strip(),
            "confidence": sum(segment.confidence for segment in spoken) / len(spoken),
            "alternatives": [],
            "language": language,
        }
