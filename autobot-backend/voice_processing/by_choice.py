# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One file recognised by what was chosen (#24187), for the paths that otherwise run this server's model.

Each asks here first. ``None`` means this server is chosen and the caller does its own work. A chosen external
provider gets the audio, as 16 kHz mono WAV, or the request is refused with the reason; this server never takes
over. Audio whose language nobody named or could hear goes without one where the provider detects it, else under
the language set for speech, or is refused (``providers/unnamed_language.py``).
"""

from __future__ import annotations

import asyncio
import os
import wave
from typing import Optional

import numpy as np
from fastapi import HTTPException

from autobot_shared.logging_manager import get_logger
from voice_processing import providers as speech
from voice_processing.providers import selection

logger = get_logger(__name__)

NOT_CONFIGURED_DETAIL = "Speech recognition is not configured"
_RECOGNITION_ANSWERS = {
    speech.NOT_CONFIGURED: (503, NOT_CONFIGURED_DETAIL),
    speech.LANGUAGE_UNDECIDED: (422, "Name the language: speech of an undecided language is not sent to a provider"),
    speech.LANGUAGE_NOT_SUPPORTED: (422, "The chosen speech provider does not take this language"),
    speech.LANGUAGE_NOT_SET: (
        422,
        "The chosen speech provider cannot detect the language. Name it, or set voice_interface.stt_language",
    ),
    speech.PROVIDER_UNAVAILABLE: (503, "The chosen speech provider cannot be used: check that its key is stored"),
    speech.PROVIDER_FAILED: (502, "The chosen speech provider could not recognise this audio"),
    speech.ENGINE_FAILED: (502, "The chosen speech provider could not recognise this audio"),
}
_AUDIO_NOT_READ = "The audio could not be read"


class RecognitionRefused(HTTPException):
    """Nothing was recognised, and nothing else will be tried; ``status_code`` and ``detail`` reach the caller."""


def _refusal_for(code: str) -> RecognitionRefused:
    status, detail = _RECOGNITION_ANSWERS[code]
    return RecognitionRefused(status_code=status, detail=detail)


async def chosen_provider() -> Optional[str]:
    """The external provider in use, None for this server. Raises :class:`RecognitionRefused` when unconfigured."""
    choice = await asyncio.to_thread(selection.recognition_choice)
    if choice is None:
        raise _refusal_for(speech.NOT_CONFIGURED)
    return None if choice == selection.LOCAL else choice


async def _heard_language(wav_path: str) -> str:
    """The language heard in *wav_path*, "" when it cannot be decided. The audio stays here."""
    from voice_processing.language_detection import SOURCE_AUDIO, LanguageDetectionService

    detected = await LanguageDetectionService().detect(wav_path)
    if detected is None or detected.source != SOURCE_AUDIO or detected.code == speech.AUTO_LANGUAGE:
        return ""
    return detected.code


async def _send_one(wav_path: str, code: str, session: speech.ExternalSession):
    try:
        return await speech.get_speech_provider_registry().transcribe_with_fallback(wav_path, code, session)
    except speech.TranscriptionUnavailableError as exc:
        logger.warning("The chosen speech provider did not recognise a file: %s", exc)
        raise _refusal_for(exc.code) from exc


async def _send(wav_path: str, language: str) -> str:
    """*wav_path* through the registry, which holds the chosen provider only."""

    await asyncio.to_thread(__import__, "voice_processing.providers.registry_init")  # importing registers
    code = language.split("-")[0].strip().lower() or await _heard_language(wav_path) or speech.AUTO_LANGUAGE
    outcome = await _send_one(wav_path, code, speech.ExternalSession())
    return " ".join(s.text.strip() for s in outcome.segments if s.text.strip())


async def file_text(path: str, language: str = "") -> Optional[str]:
    """The provider's text of the audio file at *path*; None when this server is chosen."""
    if await chosen_provider() is None:
        return None
    from media.audio.ffmpeg_service import FFmpegService
    from media.audio.work_dir import decode_work_dir

    with decode_work_dir() as work_dir:
        wav_path = os.path.join(work_dir, "speech.wav")
        try:
            await FFmpegService().extract_audio(input_path=path, output_path=wav_path)
        except (RuntimeError, asyncio.TimeoutError) as exc:
            logger.warning("Could not decode audio for the speech provider: %s", type(exc).__name__)
            raise RecognitionRefused(status_code=422, detail=_AUDIO_NOT_READ) from exc
        return await _send(wav_path, language)


def _write_samples(path: str, samples: np.ndarray, rate: int) -> None:
    with wave.open(path, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes((np.clip(samples, -1.0, 1.0) * 32767).astype("<i2").tobytes())


async def samples_text(samples: np.ndarray, rate: int, language: str = "") -> Optional[str]:
    """As :func:`file_text` for mono float *samples* at *rate*."""
    if await chosen_provider() is None:
        return None
    from media.audio.work_dir import decode_work_dir

    with decode_work_dir() as work_dir:
        path = os.path.join(work_dir, "speech.wav")
        await asyncio.to_thread(_write_samples, path, samples, rate)
        return await _send(path, language)


async def upload_text(data: bytes, language: str = "") -> Optional[str]:
    """As :func:`file_text` for the bytes of a file in any supported container."""
    if await chosen_provider() is None:
        return None
    from autobot_shared.audio_params import STT_SAMPLE_RATE
    from media.audio.decode import UndecodableAudioError, decoded_audio

    try:
        async with decoded_audio(data) as audio:
            if isinstance(audio, str):
                return await _send(audio, language)
            return await samples_text(audio, STT_SAMPLE_RATE, language)
    except UndecodableAudioError as exc:
        raise RecognitionRefused(status_code=422, detail=_AUDIO_NOT_READ) from exc


async def clip_result(audio: bytes, language: str) -> Optional[dict]:
    """``/voice/transcribe``'s answer from the chosen provider; None when this server is chosen."""
    text = await upload_text(audio, language)
    if text is None:
        return None
    from voice_processing.hallucination_filter import is_silence_hallucination

    if text and is_silence_hallucination(text, language.split("-")[0] or None):
        text = ""
    return {"text": text, "language": language or "unknown", "confidence": 0.9 if text else 0.0}
