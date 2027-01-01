# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the voice routes answer when speech output cannot be produced.

Every answer carries a fixed code and message: a worker's or a socket's error text goes to the log only.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import aclosing, contextmanager

import aiohttp
from fastapi import HTTPException
from starlette.requests import ClientDisconnect

from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
from services.speech_output import TEXT_TOO_LONG_CODE, SpeechTextTooLong, text_too_long_message
from services.synthetic_audio import UnmarkableAudio
from services.tts_client import TTSReferenceAudioRejected, TTSVoiceNotFound, TTSWorkerUnavailable
from services.tts_stream_framing import STREAM_VOICE_NOT_FOUND_CODE, TTSStreamFailed
from services.tts_worker_setup import SETUP_ACTION, TTSWorkerNotConfigured

logger = get_logger(__name__)

SPEECH_UNAVAILABLE_CODE = "voice.speech_unavailable"
#: This installation has no speech worker: not an outage, and retrying does not help (#19866).
SPEECH_NOT_INSTALLED_CODE = "voice.speech_not_installed"
#: How often a request that waits for its first audio is asked whether its client is still there.
_CLIENT_CHECK_SECONDS = 0.5

#: The speech service cannot answer: none is installed, it is not reachable, it is too slow, or it failed itself.
#: A request it refused is not one of these. Audio that cannot be marked as synthetic is not sent, so it is one.
SPEECH_SERVICE_DOWN = (TTSWorkerUnavailable, aiohttp.ClientError, asyncio.TimeoutError, OSError, UnmarkableAudio)


def log_speech_failure(what: str, exc: BaseException) -> None:
    """Log a failed request for speech; an installation without a speech worker says so once per process (#19866)."""
    if isinstance(exc, TTSWorkerNotConfigured):
        log_once(logger, logging.WARNING, "speech-not-installed-request", "Speech was asked for: %s", exc)
    else:
        logger.error("%s: %s", what, exc)


def _not_installed(exc: TTSWorkerNotConfigured) -> HTTPException:
    """The coded 503 for an installation without a speech worker; the message says what to do."""
    log_speech_failure("Speech output is not installed", exc)
    message = f"Speech output is not installed on this server. An administrator can set it up: {SETUP_ACTION}"
    return HTTPException(status_code=503, detail={"code": SPEECH_NOT_INSTALLED_CODE, "message": message})


def speech_unavailable(exc: BaseException) -> HTTPException:
    """The coded 503 for a speech service that is down, or one that was never installed (#19866)."""
    if isinstance(exc, TTSWorkerNotConfigured):
        return _not_installed(exc)
    logger.warning("Speech output is not available: %s: %s", type(exc).__name__, exc)
    return HTTPException(
        status_code=503,
        detail={"code": SPEECH_UNAVAILABLE_CODE, "message": "Speech output is not available on this server"},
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


@contextmanager
def speech_failures() -> Iterator[None]:
    """Answer a coded 404 for an unknown voice, a 413 for a text over the limit, and a 503 for a service that is
    down or a broken stream."""
    try:
        yield
    except SpeechTextTooLong as exc:
        raise text_too_long() from exc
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
