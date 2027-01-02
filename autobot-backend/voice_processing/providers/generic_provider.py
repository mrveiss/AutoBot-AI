# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Generic Speech Provider

Wraps existing AutoBot speech recognition (Google/Sphinx/Whisper)
for languages without specialized providers.
Part of Issue MVA-2185.
"""

import asyncio
import os
import time
from typing import List, Optional

from autobot_shared.audio_params import STT_CHANNELS, STT_SAMPLE_RATE
from autobot_shared.audio_wav import wav_duration_seconds
from autobot_shared.logging_manager import get_logger
from media.audio.wav_reader import open_wav
from voice_processing.models import AudioInput, SpeechRecognitionResult
from voice_processing.providers import (
    ProviderFailed,
    ProviderUnavailable,
    SpeechProvider,
    TranscriptSegment,
    failures_as_provider_failed,
)
from voice_processing.speech_audio import BARE_WAV_HEADER_BYTES
from voice_processing.speech_recognition import SpeechRecognitionEngine

logger = get_logger(__name__)

#: Languages the generic provider (and the local Whisper provider, #17778) cover.
GENERIC_LANGUAGES = (
    "en",  # English
    "de",  # German
    "es",  # Spanish
    "fr",  # French
    "ru",  # Russian
    "zh",  # Chinese
    "ja",  # Japanese
    "ko",  # Korean
)


class GenericProvider(SpeechProvider):
    """Generic speech provider using AutoBot's existing recognition engine."""

    # recognize_google sends the audio to a third party, so this runs only when chosen: never as an automatic
    # fallback (owner rulings of 2026-10-30/31 on #18229, which replace #17781 AC3).
    is_external = True

    def __init__(self):
        """Initialize generic provider with speech recognition engine."""
        self.engine = SpeechRecognitionEngine(use_google=True)

    async def transcribe(self, audio_path: str, language: Optional[str] = None) -> List[TranscriptSegment]:
        """Transcribe audio using generic recognition engine.

        Args:
            audio_path: Path to audio file
            language: BCP-47 language code (e.g., 'en', 'de')

        Returns:
            List of transcript segments
        """
        if not self.is_available():
            raise ProviderUnavailable(self._unavailable_reason())
        if not os.path.exists(audio_path):
            raise ProviderFailed("Generic: audio file not found")
        with failures_as_provider_failed(self.provider_name):
            audio_input = await self._load_audio_input(audio_path)
            if "load_error" in audio_input.metadata:
                raise ProviderFailed(f"Generic: {audio_input.metadata['load_error']}")
            lang = language or "en"
            result: SpeechRecognitionResult = await self.engine.transcribe_audio(audio_input, language=lang)
            segments = self._convert_to_segments(result, audio_input.duration)
        logger.info("Generic provider transcription completed: %d segments", len(segments))
        return segments

    def is_available(self) -> bool:
        """Generic can run only when the engine has a recognizer (the SpeechRecognition library)."""
        return self.engine.recognizer is not None

    def _unavailable_reason(self) -> str:
        """What is missing when :meth:`is_available` is False."""
        return "Generic: the SpeechRecognition library is not available"

    async def _load_audio_input(self, audio_path: str) -> AudioInput:
        """Load a WAV file into a complete AudioInput.

        Sample rate, channel count and sample width come from the WAV header
        (RIFF or RF64), not from assumptions. Issue #17778: both constructions
        here omitted the required ``format``/``channels``/``timestamp`` fields, so
        every call raised ``TypeError`` and ``transcribe`` reported ``[]``.

        Args:
            audio_path: Path to audio file

        Returns:
            AudioInput; on an unreadable file one with empty data and ``load_error``.
        """
        try:
            return await asyncio.to_thread(self._wav_audio_input, audio_path)
        except Exception as e:
            logger.error(f"Failed to load audio file {audio_path}: {e}")
            return AudioInput(
                audio_id=os.path.basename(audio_path),
                audio_data=b"",
                sample_rate=STT_SAMPLE_RATE,
                duration=0.0,
                format="wav",
                channels=STT_CHANNELS,
                timestamp=time.time(),
                metadata={"source_file": audio_path, "load_error": str(e)},
            )

    @staticmethod
    def _wav_audio_input(audio_path: str) -> AudioInput:
        """Read *audio_path* as WAV (RIFF or RF64); raises on a corrupt or non-WAV file. BLOCKING."""
        with open_wav(audio_path) as wav:
            sample_rate, channels, width = wav.getframerate(), wav.getnchannels(), wav.getsampwidth()
            if sample_rate <= 0:
                # A corrupt header is a load error, not a zero-duration input nobody
                # mentions (review on #17887): the shared duration helper never raises.
                raise ValueError(f"WAV header declares frame rate {sample_rate}")
            frames = wav.readframes(wav.getnframes())
            if not frames and os.path.getsize(audio_path) > BARE_WAV_HEADER_BYTES:
                # A streaming placeholder in the header: a failure, never "heard nothing" (#16807).
                raise ValueError("WAV header states no audio length")
            # A cut-off file holds less than its header states: the length is of the audio that is there.
            duration = wav_duration_seconds(wav, file_bytes=os.path.getsize(audio_path))
        return AudioInput(
            audio_id=os.path.basename(audio_path),
            audio_data=frames,
            sample_rate=sample_rate,
            duration=duration,
            format="wav",
            channels=channels,
            timestamp=time.time(),
            metadata={"source_file": audio_path, "sample_width": width},
        )

    def _convert_to_segments(self, result: SpeechRecognitionResult, duration: float) -> List[TranscriptSegment]:
        """One segment for the whole transcript, from where speech starts to where it ends.

        The engine returns one text for the recording, so it cannot be divided between the stretches of speech.
        Without detected speech the segment spans the recording (*duration* seconds).
        """
        if not result.transcription.strip():
            return []  # the engine ran and heard nothing
        found = result.speech_segments
        return [
            TranscriptSegment(
                text=result.transcription,
                start_time=found[0]["start_time"] if found else 0.0,
                end_time=found[-1]["end_time"] if found else duration,
                confidence=result.confidence,
                language=result.language,
            )
        ]

    @property
    def provider_name(self) -> str:
        """Return provider name."""
        return "Generic (Google/Sphinx)"

    @property
    def supported_languages(self) -> List[str]:
        """Return supported languages.

        Generic provider supports many languages via Google Speech API.
        """
        return list(GENERIC_LANGUAGES)
