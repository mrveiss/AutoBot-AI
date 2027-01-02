# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one way a text is spoken (#24405).

The HTTP routes, the one-off clone and the voice connection all come here, so the length limit, the choice of
speech service, the voice and the synthetic-audio marker are decided in one place. Who may ask is the caller's
question (``api/voice_access.py``), answered before anything here is called.
"""

from collections.abc import AsyncIterator
from contextlib import aclosing

from autobot_shared.env_utils import env_int_clamped
from integrations.capability_registry import TTS, get_capability_registry
from services.personality_service import resolve_voice_id
from services.synthetic_audio import mark_wav_synthetic
from services.tts_client import get_tts_client as _canonical_tts_client

#: The longest text, in characters, that one request may have spoken (#24405).
MAX_TEXT_CHARS = env_int_clamped("AUTOBOT_VOICE_MAX_TEXT_CHARS", 2000, 1, 100_000)
#: The code a longer text is refused with, by the routes and by the voice connection.
TEXT_TOO_LONG_CODE = "voice.text_too_long"


class SpeechTextTooLong(ValueError):
    """A text longer than ``MAX_TEXT_CHARS``."""


def text_too_long_message() -> str:
    """What a caller is told; it names the limit."""
    return f"The text is longer than {MAX_TEXT_CHARS} characters, the most that is spoken in one request"


def admit(text: str) -> None:
    """Raise :class:`SpeechTextTooLong` for a text over the limit. Call before any work on it.

    A form sends each line break as two characters; the page counted it as one, and so does this.
    """
    if len(text.replace("\r\n", "\n")) > MAX_TEXT_CHARS:
        raise SpeechTextTooLong(text_too_long_message())


def resolve_tts_provider():
    """Resolve the TTS provider through the CapabilityRegistry (#22270).

    Falls back to the canonical client when the registry holds no TTS provider.
    """
    impls = get_capability_registry().resolve(TTS)
    return impls[0] if impls else _canonical_tts_client()


async def whole_wav(text: str, voice_id: str = "", language: str = "") -> bytes:
    """*text* as one marked WAV; an empty *voice_id* takes the personality's voice."""
    admit(text)
    voice = resolve_voice_id(voice_id, language)
    return mark_wav_synthetic(await resolve_tts_provider().synthesize(text, voice_id=voice, language=language))


async def wav_chunks(text: str, voice_id: str = "", language: str = "") -> AsyncIterator[bytes]:
    """*text* as marked WAV chunks, each yielded as the worker produces it.

    ``stream_or_synthesize`` degrades to one whole utterance on a worker without the streaming route (#12886).
    Closing this generator closes the request to the worker (#12501).
    """
    admit(text)
    tts = resolve_tts_provider()
    voice = resolve_voice_id(voice_id, language)
    async with aclosing(tts.stream_or_synthesize(text, voice_id=voice, language=language)) as stream:
        async for chunk in stream:
            if chunk:  # an empty clip is no audio, and framed or sent it would read as some (#19866)
                yield mark_wav_synthetic(chunk)


async def cloned_wav(text: str, reference_audio: bytes) -> bytes:
    """*text* in the voice of *reference_audio*, as one marked WAV. The speaker's consent is the caller's."""
    admit(text)
    return mark_wav_synthetic(await resolve_tts_provider().clone_voice(text, reference_audio))
