# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An upload longer than a clip, sent to a route that otherwise takes clips whole (#23731)."""

import asyncio
import os

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from media.audio.chunked_transcription import transcribe_long_recording
from media.audio.decode import (
    UndecodableAudioError,
    decoded_audio,
    may_exceed_clip_limit,
    sniff_suffix,
    too_large_for_a_clip,
)
from media.audio.disk_reserve import MediaLimitError, require_disk_reserve
from media.audio.ffmpeg_service import get_ffmpeg_service
from media.audio.work_dir import decode_work_dir

logger = get_logger(__name__)


def _write_probe(work_dir: str, suffix: str, data: bytes) -> str:
    require_disk_reserve(work_dir, len(data))
    path = os.path.join(work_dir, f"probe{suffix}")
    with open(path, "wb") as fh:
        fh.write(data)
    return path


async def _upload_seconds(path: str) -> float | None:
    """The length the header states, else the one the packets span; None when neither can be read."""
    ffmpeg = get_ffmpeg_service()
    try:
        seconds = await ffmpeg.header_duration(path)
        return seconds if seconds is not None else await ffmpeg.packet_duration(path)
    except MediaLimitError:
        raise  # a full disk is the caller's to answer, not an unknown length
    except (RuntimeError, asyncio.TimeoutError) as exc:
        logger.warning("Could not measure an upload's length: %s", exc)
        return None


async def is_long_upload(data: bytes) -> bool:
    """True when the audio is longer than a clip; nothing is decoded.

    A browser recording states no length, so its packets are read. A file that cannot be measured counts as long
    only when it is too large to be a clip. False for what is not a known container: the caller's path answers.
    """
    if not may_exceed_clip_limit(data):
        return False
    try:
        suffix = sniff_suffix(data)
    except UndecodableAudioError:
        return False
    with decode_work_dir() as work_dir:
        path = await asyncio.to_thread(_write_probe, work_dir, suffix, data)
        seconds = await _upload_seconds(path)
    if seconds is None:
        return too_large_for_a_clip(data)
    return seconds > float(env("AUTOBOT_AUDIO_DECODE_MAX_SECONDS"))


async def transcribe_if_long(data: bytes, language: str, model_language: str = "") -> dict | None:
    """The piece-by-piece result for a long upload; None for one the caller takes whole.

    Audio that cannot be decoded here is also the caller's: its own path answers for it, as before.
    """
    if not may_exceed_clip_limit(data):
        return None
    try:
        async with decoded_audio(data) as audio:
            if not isinstance(audio, str):
                return None
            transcript, _seconds = await transcribe_long_recording(
                audio, language=language, model_language=model_language
            )
    except UndecodableAudioError:
        return None
    used = transcript.given_language or "unknown"
    return {"text": transcript.text, "language": used, "confidence": 0.9 if transcript.text else 0.0}
