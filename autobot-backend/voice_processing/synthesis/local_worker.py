# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The speech worker as a speech-output provider (#23066): the one place outside it that asks for its client.

Every call goes to ``services/tts_client.py`` as it was made. The client is looked up at each call.
"""

from collections.abc import AsyncIterator
from typing import Any

from services import tts_client
from voice_processing.synthesis import LOCAL_PROVIDER_ID, SynthesisProvider

#: The languages the speech worker speaks. Its role loads the model without naming one, which is the English one;
#: another language would be read by it (#20113).
WORKER_SPEECH_LANGUAGES = ("en",)


class LocalWorkerSynthesis(SynthesisProvider):
    """The speech worker on this installation's own servers."""

    provider_id = LOCAL_PROVIDER_ID
    is_external = False
    supported_languages = WORKER_SPEECH_LANGUAGES

    async def is_available(self) -> bool:
        return await tts_client.get_tts_client().is_available()

    async def synthesize(self, text: str, *args: Any, **kwargs: Any) -> bytes:
        return await tts_client.get_tts_client().synthesize(text, *args, **kwargs)

    def stream_or_synthesize(self, text: str, *args: Any, **kwargs: Any) -> AsyncIterator[bytes]:
        return tts_client.get_tts_client().stream_or_synthesize(text, *args, **kwargs)

    async def clone_voice(self, text: str, reference_audio: bytes) -> bytes:
        return await tts_client.get_tts_client().clone_voice(text, reference_audio)

    async def list_voices(self) -> list[dict]:
        return await tts_client.get_tts_client().list_voices()

    async def create_voice(self, name: str, audio_bytes: bytes, *args: Any, **kwargs: Any) -> dict:
        return await tts_client.get_tts_client().create_voice(name, audio_bytes, *args, **kwargs)

    async def delete_voice(self, voice_id: str) -> bool:
        return await tts_client.get_tts_client().delete_voice(voice_id)
