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
from typing import Any, Dict, Optional

from voice_processing.models import AudioInput
from voice_processing.speech_audio import SpeechAudio, wav_bytes
from voice_processing.speech_detection import timed_by_caller
from voice_processing.speech_recognition import DEFAULT_COMMAND_LANGUAGE, SpeechRecognitionEngine


def write_wav(audio_input: AudioInput, path: str) -> None:
    """*audio_input* written to *path* as a WAV file (:func:`wav_bytes`)."""
    data = wav_bytes(audio_input)  # refused input leaves no file behind
    with open(path, "wb") as fh:
        fh.write(data)


class RegistryRecognitionEngine(SpeechRecognitionEngine):
    """:class:`SpeechRecognitionEngine` whose transcript comes from the provider registry."""

    engine_name = "speech_provider_registry"

    @property
    def has_recognition(self) -> bool:
        """Always (not the placeholder): the registry does not depend on this engine's own recognizer."""
        return True

    def can_transcribe_commands(self) -> bool:
        """Whether a provider of the command language can run: a local one that says so, or an external one.

        The registry's chain holds an external provider only while it is the one the user chose (#18233). It is
        not asked: ``is_available`` reads the vault, on the event loop here. A cloud provider is registered only
        when it was configured at startup, so one in the chain is taken as usable. The answer covers what is
        registered: startup registers, and this never does.
        """
        # Imported here for the same cycle as in _perform_speech_recognition.
        from voice_processing.providers import get_speech_provider_registry

        providers = get_speech_provider_registry().get_all_providers(DEFAULT_COMMAND_LANGUAGE)
        return any(provider.is_external or provider.is_available() for provider in providers)

    async def _perform_speech_recognition(
        self, audio_input: AudioInput, language: str = "en", audio: Optional[SpeechAudio] = None
    ) -> Dict[str, Any]:
        """The registry's answer for *language*; raises when no provider can run.

        A provider takes a file and reads it itself, so the shared decoding *audio* is not used here.
        """
        # Imported here: the registry's providers import the engine this class extends.
        from voice_processing.providers import registry_init  # noqa: F401 -- registers the providers on import
        from voice_processing.providers import get_speech_provider_registry

        with tempfile.TemporaryDirectory() as work_dir:
            path = os.path.join(work_dir, "command.wav")
            await asyncio.to_thread(write_wav, audio_input, path)
            with timed_by_caller():  # this engine scans the audio itself; a provider need not scan it again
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
