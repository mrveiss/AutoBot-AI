# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the voice routes answer when speech output cannot be produced.

Every answer carries a fixed code and message: a worker's or a socket's error text goes to the log only.
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import aclosing, contextmanager

import aiohttp
from fastapi import HTTPException
from starlette.requests import ClientDisconnect

from autobot_shared.logging_manager import get_logger
from services.speech_output import (
    LANGUAGE_NOT_SPOKEN_CODE,
    LANGUAGE_NOT_SPOKEN_MESSAGE,
    PROVIDER_CANNOT_CODE,
    PROVIDER_CANNOT_MESSAGE,
    SPEECH_NOT_CONFIGURED_CODE,
    SPEECH_NOT_CONFIGURED_MESSAGE,
    TEXT_TOO_LONG_CODE,
    SpeechLanguageNotSpoken,
    SpeechOutputNotConfigured,
    SpeechProviderCannot,
    SpeechTextTooLong,
    text_too_long_message,
)
from services.synthetic_audio import UnmarkableAudio
from services.tts_client import TTSReferenceAudioRejected, TTSVoiceNotFound, TTSWorkerUnavailable
from services.tts_stream_framing import STREAM_VOICE_NOT_FOUND_CODE, TTSStreamFailed

logger = get_logger(__name__)

SPEECH_UNAVAILABLE_CODE = "voice.speech_unavailable"
#: How often a request that waits for its first audio is asked whether its client is still there.
_CLIENT_CHECK_SECONDS = 0.5

#: The speech service cannot answer: none is installed, it is not reachable, it is too slow, or it failed itself.
#: A request it refused is not one of these. Audio that cannot be marked as synthetic is not sent, so it is one.
SPEECH_SERVICE_DOWN = (TTSWorkerUnavailable, aiohttp.ClientError, asyncio.TimeoutError, OSError, UnmarkableAudio)


def speech_unavailable(exc: BaseException) -> HTTPException:
    """The coded 503 for a speech service that is down (#19866)."""
    logger.warning("Speech output is not available: %s: %s", type(exc).__name__, exc)
    return HTTPException(
        status_code=503,
        detail={"code": SPEECH_UNAVAILABLE_CODE, "message": "Speech output is not available on this server"},
    )


def speech_not_configured() -> HTTPException:
    """The coded 503 while no speech provider is chosen (#23066)."""
    return HTTPException(
        status_code=503, detail={"code": SPEECH_NOT_CONFIGURED_CODE, "message": SPEECH_NOT_CONFIGURED_MESSAGE}
    )


def reference_rejected(exc: TTSReferenceAudioRejected) -> HTTPException:
    """The worker could not decode the reference either: the client's file, a coded 422, never a 500 (#18477)."""
    # Function-local: the media package import chain is not inert (see voice._whisper_sync).
    from media.audio.reference_wav import UNSUPPORTED_AUDIO_CODE  # noqa: PLC0415

    logger.warning("TTS worker rejected the reference audio: %s", exc)
    return HTTPException(
        status_code=422, detail={"code": UNSUPPORTED_AUDIO_CODE, "message": "The audio could not be decoded"}
    )


def voice_not_found() -> HTTPException:
    """The coded 404 for a voice the speech service does not have."""
    logger.warning("Speech was asked for with a voice the speech service does not have")
    return HTTPException(status_code=404, detail={"code": STREAM_VOICE_NOT_FOUND_CODE, "message": "Voice not found"})


def text_too_long() -> HTTPException:
    """The coded 413 for a text over the limit; the message names it (#24405)."""
    return HTTPException(status_code=413, detail={"code": TEXT_TOO_LONG_CODE, "message": text_too_long_message()})


def language_not_spoken() -> HTTPException:
    """The coded 422 for a voice turn in a language the speech service cannot speak (#20113)."""
    return HTTPException(
        status_code=422, detail={"code": LANGUAGE_NOT_SPOKEN_CODE, "message": LANGUAGE_NOT_SPOKEN_MESSAGE}
    )


def provider_cannot() -> HTTPException:
    """The coded 422 for what the chosen speech provider does not do (#23066)."""
    return HTTPException(status_code=422, detail={"code": PROVIDER_CANNOT_CODE, "message": PROVIDER_CANNOT_MESSAGE})


@contextmanager
def speech_failures() -> Iterator[None]:
    """Answer a coded 404 for an unknown voice, a 413 for a text over the limit, a 422 for
    a language that is not spoken or something the chosen provider cannot do, and a 503 for speech that is not
    configured, a service that is down or a broken stream."""
    try:
        yield
    except SpeechTextTooLong as exc:
        raise text_too_long() from exc
    except SpeechLanguageNotSpoken as exc:
        raise language_not_spoken() from exc
    except SpeechProviderCannot as exc:
        raise provider_cannot() from exc
    except SpeechOutputNotConfigured as exc:  # before SPEECH_SERVICE_DOWN: it is one of those, with its own code
        raise speech_not_configured() from exc
    except SPEECH_SERVICE_DOWN as exc:
        raise speech_unavailable(exc) from exc
    except TTSVoiceNotFound as exc:
        raise voice_not_found() from exc
    except TTSStreamFailed as exc:  # before the first chunk; the code is the worker's own
        if exc.code == STREAM_VOICE_NOT_FOUND_CODE:
            raise voice_not_found() from exc
        raise speech_unavailable(exc) from exc


async def _first_chunk(chunks: AsyncIterator[bytes], client_left: Callable[[], Awaitable[bool]]) -> bytes | None:
    """The first of *chunks*, None when it holds none; ``ClientDisconnect`` once nobody waits for it any more."""
    pulling = asyncio.ensure_future(anext(chunks, None))
    try:
        while not pulling.done():
            await asyncio.wait({pulling}, timeout=_CLIENT_CHECK_SECONDS)
            if not pulling.done() and await client_left():
                raise ClientDisconnect()
        return pulling.result()
    finally:
        if not pulling.done():  # ends the synthesis: the cancelled generator closes its request to the worker
            pulling.cancel()
            await asyncio.wait({pulling})


async def with_first_chunk(
    chunks: AsyncIterator[bytes], client_left: Callable[[], Awaitable[bool]]
) -> AsyncIterator[bytes]:
    """*chunks* again, with the first one already pulled; a stream that holds none raises ``TTSStreamFailed``.

    A streamed response commits its status before its body, so a service that is down, or one that answers with no
    audio, has to fail here to be answered with a status at all (#19866). Nothing watches the client before that body
    begins, so *client_left* is asked here.
    """
    first = await _first_chunk(chunks, client_left)
    if first is None:
        raise TTSStreamFailed("TTS stream held no audio")

    async def _replayed() -> AsyncIterator[bytes]:
        async with aclosing(chunks):
            yield first
            async for chunk in chunks:
                yield chunk

    return _replayed()
