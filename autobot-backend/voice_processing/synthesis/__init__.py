# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The speech-output providers (#23066): what one offers, and the id of the one on this server.

An install's administrator chooses the provider (``selection.py``); the chosen one fills the ``TTS`` capability
slot and ``services/speech_output.py`` asks it. No provider ever answers for another.
"""

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Sequence
from typing import Any

#: The provider on this server: the speech worker. Saved as the choice.
LOCAL_PROVIDER_ID = "local"
#: The other provider on this server: the offline engine, espeak-ng through pyttsx3. Saved as the choice.
OFFLINE_PROVIDER_ID = "offline"
#: The providers on this installation's own servers.
OWN_PROVIDER_IDS = (LOCAL_PROVIDER_ID, OFFLINE_PROVIDER_ID)
#: The first external provider: the OpenAI-compatible speech server an administrator names. Saved as the choice.
OPENAI_COMPATIBLE_PROVIDER_ID = "openai_compatible"


class SynthesisProvider(ABC):
    """One way to speak a text. Audio is WAV."""

    provider_id: str
    #: True: the text is sent to a company outside AutoBot.
    is_external: bool
    #: The languages it speaks; a voice turn in any other is refused.
    supported_languages: Sequence[str]
    #: True: ``synthesize`` also takes a speaking ``rate``.
    takes_rate: bool = False
    #: True: the personality's voice ids (the speech worker's) mean something to it.
    takes_personality_voices: bool = True
    #: True: an administrator edits its voices, so they are asked for each time, not kept.
    voices_are_editable: bool = False

    def configured(self) -> bool:
        """Whether an administrator has set up what it needs. May BLOCK."""
        return True

    def installed(self) -> bool:
        """Whether what it needs is on this server. May BLOCK."""
        return True

    @abstractmethod
    async def is_available(self) -> bool:
        """Whether it can speak now."""

    @abstractmethod
    async def synthesize(self, text: str, voice_id: str = "", language: str = "") -> bytes:
        """*text* as one WAV."""

    @abstractmethod
    def stream_or_synthesize(self, text: str, voice_id: str = "", language: str = "") -> AsyncIterator[bytes]:
        """*text* as WAV chunks, each as soon as it is made."""

    @abstractmethod
    async def clone_voice(self, text: str, reference_audio: bytes) -> bytes:
        """*text* in the voice of *reference_audio*."""

    @abstractmethod
    async def list_voices(self) -> list[dict]:
        """The voices a person may choose from."""

    @abstractmethod
    async def create_voice(self, name: str, audio_bytes: bytes, *args: Any, **kwargs: Any) -> dict:
        """Keep a voice made from reference audio."""

    @abstractmethod
    async def delete_voice(self, voice_id: str) -> bool:
        """Delete a kept voice."""
