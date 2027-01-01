# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The offline engine as a speech-output provider (#23066): espeak-ng through pyttsx3, on this server.

Only an administrator's choice selects it. It has one voice and no voice cloning. The engine itself is
``services/offline_speech.py``, and this provider is its one caller.
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable
from typing import Any

from autobot_shared.logging_manager import get_logger
from services.offline_speech import DEFAULT_RATE, DEFAULT_VOLUME, get_offline_speech_engine
from services.speech_output import PROVIDER_CANNOT_MESSAGE, SpeechProviderCannot
from services.tts_client import TTSWorkerUnavailable
from services.tts_rate import checked_rate, wpm_from_rate_factor
from voice_processing.synthesis import OFFLINE_PROVIDER_ID, SynthesisProvider

logger = get_logger(__name__)

#: The engine is asked for no voice by language, so it reads with its default one, which is the English one.
OFFLINE_SPEECH_LANGUAGES = ("en",)
#: Its one voice; named after the engine, so the name needs no translation.
_VOICE = {"id": "default", "name": "espeak-ng", "builtin": True}


async def _ask_engine(call: Awaitable[Any]) -> Any:
    """What *call* of the engine answers; any failure of it is "cannot speak now"."""
    try:
        return await call
    except Exception as exc:  # pyttsx3 and its drivers raise what they like
        logger.warning("The offline speech engine failed: %s: %s", type(exc).__name__, exc)
        raise TTSWorkerUnavailable("The offline speech engine failed") from exc


class OfflineSpeechSynthesis(SynthesisProvider):
    """espeak-ng on this installation's own server."""

    provider_id = OFFLINE_PROVIDER_ID
    is_external = False
    supported_languages = OFFLINE_SPEECH_LANGUAGES
    takes_default_settings = True
    takes_personality_voices = False

    def installed(self) -> bool:
        return get_offline_speech_engine().available

    async def is_available(self) -> bool:
        return await asyncio.to_thread(self.installed)

    async def synthesize(self, text: str, voice_id: str = "", language: str = "", rate: float | None = None) -> bytes:
        speed = wpm_from_rate_factor(checked_rate(rate))
        audio = await _ask_engine(get_offline_speech_engine().synthesize_wav(text, speed))
        if not audio:
            raise TTSWorkerUnavailable("The offline speech engine made no audio")
        return audio

    async def stream_or_synthesize(
        self, text: str, voice_id: str = "", language: str = "", rate: float | None = None
    ) -> AsyncIterator[bytes]:
        yield await self.synthesize(text, rate=rate)

    async def speak(self, text: str, rate: float = DEFAULT_RATE, volume: float = DEFAULT_VOLUME) -> None:
        """Say *text* on this host's audio device."""
        await _ask_engine(get_offline_speech_engine().speak(text, rate, volume))

    async def list_voices(self) -> list[dict]:
        return [dict(_VOICE)]

    async def clone_voice(self, text: str, reference_audio: bytes) -> bytes:
        raise SpeechProviderCannot(PROVIDER_CANNOT_MESSAGE)

    async def create_voice(self, name: str, audio_bytes: bytes, *args: Any, **kwargs: Any) -> dict:
        raise SpeechProviderCannot(PROVIDER_CANNOT_MESSAGE)

    async def delete_voice(self, voice_id: str) -> bool:
        raise SpeechProviderCannot(PROVIDER_CANNOT_MESSAGE)
