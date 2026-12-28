# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Helpers of the knowledge audio routes in ``api/knowledge.py`` (#18014, #23209, #23678)."""

import asyncio
import contextlib
import os
import tempfile
from typing import AsyncIterator

from fastapi import HTTPException

from api.schemas_knowledge_audio import AudioIngestRequest
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_hf_models import SPEECH_TO_TEXT_SIZE, whisper_size

logger = get_logger(__name__)


def form_whisper_model(value: object) -> str:
    """The multipart ``whisper_model`` field, checked like the URL route's; an unknown size is a 400."""
    try:
        return whisper_size(value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Unknown whisper_model size") from exc


def require_audio_content(data: bytes, filename: str) -> str:
    """The extension of *filename*, once *data* is shown to be that kind of file (#17993); else 415."""
    from media.audio.container import ContainerMismatchError, refusal_message, require_bytes_match  # not inert (#17138)

    try:
        require_bytes_match(data, filename)
    except ContainerMismatchError as exc:
        raise HTTPException(status_code=415, detail=refusal_message(exc.claimed, exc.content)) from exc
    return os.path.splitext(filename.lower())[1]


def audio_ingest_message(requested: str, word_count: int) -> str:
    """The success message, naming the model that transcribed whatever size was requested."""
    used = f"Whisper {SPEECH_TO_TEXT_SIZE}"
    if requested != SPEECH_TO_TEXT_SIZE:
        used += f"; the requested size {requested} is not available"
    return f"Audio transcribed with {used}, and indexed ({word_count} words)"


def audio_ingest_result(requested: str, word_count: int, metadata: dict) -> dict:
    """The response fields that describe the transcription: the message, and any stretch without speech."""
    message = audio_ingest_message(requested, word_count)
    gaps = metadata.get("no_speech")
    if gaps:
        message += f". No speech found in {gaps}"
    return {"message": message, "no_speech": gaps}


def _write_temp(data: bytes, suffix: str) -> str:
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        try:
            tmp.write(data)
        except BaseException:
            os.unlink(tmp.name)  # this partial file only
            raise
        return tmp.name


@contextlib.asynccontextmanager
async def temp_media_file(data: bytes, suffix: str) -> AsyncIterator[str]:
    """*data* in a file the connector can read by path, removed on exit; written off the event loop."""
    from media.audio.work_dir import write_file  # the media package is not inert (#17138)

    path = await write_file(lambda: _write_temp(data, suffix))
    try:
        yield path
    finally:
        with contextlib.suppress(OSError):
            os.unlink(path)


async def fetch_transcript(connector, source_id: str):
    """``connector.fetch_content``, with each way of failing answered by its status and a fixed message."""
    # Imported here: these packages pull the decode and speech stacks (#17138).
    from knowledge.connectors.audio_connector import SpeechModelUnavailableError
    from media.audio.container import ContainerMismatchError, refusal_message
    from media.audio.disk_reserve import MediaLimitError
    from media.audio.recording_energy import UnmeasurableAudioError

    try:
        return await connector.fetch_content(source_id)
    except ContainerMismatchError as exc:
        logger.warning("Audio ingest refused: %s", exc)
        raise HTTPException(status_code=415, detail=refusal_message(exc.claimed, exc.content)) from exc
    except UnmeasurableAudioError as exc:
        logger.warning("Audio ingest refused: %s", exc)
        raise HTTPException(status_code=422, detail="The recording could not be decoded") from exc
    except MediaLimitError as exc:
        logger.error("Audio ingest stopped: %s", exc)
        raise HTTPException(status_code=exc.status_code, detail=exc.user_message) from exc
    except SpeechModelUnavailableError as exc:
        logger.warning("Audio ingest has no speech recognition: %s", exc)
        raise HTTPException(status_code=503, detail="Speech recognition is not available") from exc
    except asyncio.TimeoutError as exc:
        logger.warning("Audio ingest timed out: %s", exc)
        raise HTTPException(status_code=504, detail="Transcription timed out") from exc


__all__ = [
    "AudioIngestRequest",
    "audio_ingest_message",
    "audio_ingest_result",
    "fetch_transcript",
    "form_whisper_model",
    "require_audio_content",
    "temp_media_file",
]
