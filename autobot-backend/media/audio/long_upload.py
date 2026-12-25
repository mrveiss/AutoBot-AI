# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An upload longer than a clip, sent to a route that otherwise takes clips whole (#23731)."""

from media.audio.chunked_transcription import transcribe_long_recording
from media.audio.decode import UndecodableAudioError, decoded_audio, may_exceed_clip_limit


async def is_long_upload(data: bytes) -> bool:
    """True when the decoded audio is longer than a clip; False also for audio that cannot be decoded."""
    if not may_exceed_clip_limit(data):
        return False
    try:
        async with decoded_audio(data) as audio:
            return isinstance(audio, str)
    except UndecodableAudioError:
        return False


async def transcribe_if_long(data: bytes, language: str) -> dict | None:
    """The piece-by-piece result for a long upload; None for one the caller takes whole.

    Audio that cannot be decoded here is also the caller's: its own path answers for it, as before.
    """
    if not may_exceed_clip_limit(data):
        return None
    try:
        async with decoded_audio(data) as audio:
            if not isinstance(audio, str):
                return None
            transcript, _seconds = await transcribe_long_recording(audio, language=language)
    except UndecodableAudioError:
        return None
    return {"text": transcript.text, "language": "unknown", "confidence": 0.9 if transcript.text else 0.0}
