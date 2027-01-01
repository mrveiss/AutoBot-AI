# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one way a text is spoken (#24405).

The HTTP routes, the one-off clone and the voice connection all come here, so the length limit, the choice of
speech provider, the voice and the synthetic-audio marker are decided in one place. The provider is the one the
administrator chose (``voice_processing/synthesis/selection.py``, #23066); no other one ever answers. Who may ask
is the caller's question (``api/voice_access.py``), answered before anything here is called.

The engine gets the text as ``services/speech_text.py`` prepares it (#21364). The limit is on the text as sent, and
is checked first: it is what ``/voice/limits`` states and the page cuts by.
"""

import asyncio
import io
import wave
from collections.abc import AsyncIterator
from contextlib import aclosing

from autobot_shared.env_utils import env_int_clamped
from integrations.capability_registry import TTS, get_capability_registry
from services import speech_text
from services.personality_service import resolve_voice_id
from services.synthetic_audio import mark_wav_synthetic
from services.tts_client import TTSWorkerUnavailable

#: The longest text, in characters, that one request may have spoken (#24405).
MAX_TEXT_CHARS = env_int_clamped("AUTOBOT_VOICE_MAX_TEXT_CHARS", 2000, 1, 100_000)
#: The code a longer text is refused with, by the routes and by the voice connection.
TEXT_TOO_LONG_CODE = "voice.text_too_long"
#: The code a voice turn in another language is refused with; its text stays on screen.
LANGUAGE_NOT_SPOKEN_CODE = "voice.language_not_supported"
LANGUAGE_NOT_SPOKEN_MESSAGE = "Speech output is not available in this language"
#: The code speech is refused with while no provider is chosen (#23066).
SPEECH_NOT_CONFIGURED_CODE = "voice.speech_not_configured"
SPEECH_NOT_CONFIGURED_MESSAGE = (
    "Speech output is not configured. An administrator chooses it on the SLM, under Settings, Admin, Speech"
)
#: The code for what the chosen provider does not do at all, such as keeping a voice.
PROVIDER_CANNOT_CODE = "voice.provider_cannot"
PROVIDER_CANNOT_MESSAGE = "The chosen speech provider cannot do this"


class SpeechProviderCannot(RuntimeError):
    """The chosen speech provider has no such ability."""


class SpeechTextTooLong(ValueError):
    """A text longer than ``MAX_TEXT_CHARS``."""


class SpeechLanguageNotSpoken(ValueError):
    """A voice turn's language the chosen speech provider does not speak."""


class SpeechOutputNotConfigured(TTSWorkerUnavailable):
    """No speech provider is chosen. A caller that only knows "cannot speak now" handles it as that."""


def admit_turn_language(turn_language: str) -> None:
    """Raise :class:`SpeechLanguageNotSpoken` for a voice turn in a language that cannot be spoken (#20113).

    A request without a turn language is not judged: typed chat and read-aloud are spoken as before. BLOCKING.
    """
    from voice_processing.providers.unnamed_language import hint_code  # function-local: voice imports are heavy

    code = hint_code(turn_language)
    if code and code not in resolve_tts_provider().supported_languages:
        raise SpeechLanguageNotSpoken(LANGUAGE_NOT_SPOKEN_MESSAGE)


def text_too_long_message() -> str:
    """What a caller is told; it names the limit."""
    return f"The text is longer than {MAX_TEXT_CHARS} characters, the most that is spoken in one request"


def admit(text: str) -> None:
    """Raise :class:`SpeechTextTooLong` for a text over the limit. Call before any work on it."""
    if len(text) > MAX_TEXT_CHARS:
        raise SpeechTextTooLong(text_too_long_message())


def spoken_text(text: str, language: str = "") -> str:
    """An admitted *text* as the engine gets it; ``""`` when nothing in it can be said.

    The words said for a short path are longer than the path. Where that would pass the limit, URLs and paths stay as
    written, so the engine never gets more than one request may hold.
    """
    shaped = speech_text.shape(text, speech_text.placeholders(language))
    if len(shaped) > MAX_TEXT_CHARS:
        shaped = speech_text.shape(text, None)
    return shaped if len(shaped) <= MAX_TEXT_CHARS else text


def _silent_wav() -> bytes:
    """50 ms of silence: the answer for a text with nothing to say, without asking the engine."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(24000)
        wav.writeframes(bytes(2400))
    return mark_wav_synthetic(buffer.getvalue())


def resolve_tts_provider():
    """The chosen provider, from the ``TTS`` slot of the CapabilityRegistry (#22270, #23066). BLOCKING file read.

    Raises :class:`SpeechOutputNotConfigured` while none is chosen, and ``TTSWorkerUnavailable`` when the chosen one
    is not registered. Nothing stands in for it.
    """
    from voice_processing.synthesis.selection import speech_output_choice  # function-local: voice imports are heavy

    chosen = speech_output_choice()
    if chosen is None:
        raise SpeechOutputNotConfigured(SPEECH_NOT_CONFIGURED_MESSAGE)
    for provider in get_capability_registry().resolve(TTS):
        if getattr(provider, "provider_id", None) == chosen:
            return provider
    raise TTSWorkerUnavailable("The chosen speech provider is not registered")


async def _voice_for(tts, voice_id: str, language: str) -> str:
    """The voice *tts* is asked for: the caller's or the personality's, where it has the speech worker's ids.

    A named voice reads no file. The personality's files are read, and a missing index written, off the event
    loop (#24543). On the voice connection this runs in the sentence's own task, never in the receive loop.
    """
    if not getattr(tts, "takes_personality_voices", True):
        return ""
    if voice_id:
        return resolve_voice_id(voice_id, language)
    return await asyncio.to_thread(resolve_voice_id, "", language)


async def whole_wav(text: str, voice_id: str = "", language: str = "") -> bytes:
    """*text* as one marked WAV; an empty *voice_id* takes the personality's voice."""
    admit(text)
    spoken = spoken_text(text, language)
    if not spoken:
        return _silent_wav()
    tts = await asyncio.to_thread(resolve_tts_provider)
    voice = await _voice_for(tts, voice_id, language)
    return mark_wav_synthetic(await tts.synthesize(spoken, voice_id=voice, language=language))


async def wav_chunks(text: str, voice_id: str = "", language: str = "") -> AsyncIterator[bytes]:
    """*text* as marked WAV chunks, each yielded as the worker produces it.

    The local provider's ``stream_or_synthesize`` degrades to one whole utterance on a worker without the streaming
    route (#12886).
    Closing this generator closes the request to the worker (#12501).
    """
    admit(text)
    spoken = spoken_text(text, language)
    if not spoken:
        yield _silent_wav()
        return
    tts = await asyncio.to_thread(resolve_tts_provider)
    voice = await _voice_for(tts, voice_id, language)
    async with aclosing(tts.stream_or_synthesize(spoken, voice_id=voice, language=language)) as stream:
        async for chunk in stream:
            if chunk:  # an empty clip is no audio, and framed or sent it would read as some (#19866)
                yield mark_wav_synthetic(chunk)


async def cloned_wav(text: str, reference_audio: bytes) -> bytes:
    """*text* in the voice of *reference_audio*, as one marked WAV. The speaker's consent is the caller's."""
    admit(text)
    spoken = spoken_text(text)  # the clone request names no language
    if not spoken:
        return _silent_wav()
    tts = await asyncio.to_thread(resolve_tts_provider)
    return mark_wav_synthetic(await tts.clone_voice(spoken, reference_audio))
