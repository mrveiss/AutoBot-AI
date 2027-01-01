# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One file recognised by what was chosen (#24187), for the paths that otherwise run this server's model.

Each asks here first. ``None`` means this server is chosen and the caller does its own work. A chosen external
provider gets the audio, as 16 kHz mono WAV, or the request is refused with the reason; this server never takes
over. Where nobody chose a language, the one identified here is sent. When none can be identified, a provider that
detects it gets none; the others get the one set for speech, else the page's hint, else the request is refused
(``providers/unnamed_language.py``).
"""

from __future__ import annotations

import asyncio
import os
import wave
from typing import Optional, Tuple

import numpy as np
from fastapi import HTTPException

from autobot_shared.logging_manager import get_logger
from voice_processing import providers as speech
from voice_processing.conversation_language import CARRIED, SPOKEN, VoiceTurnLanguage
from voice_processing.providers import selection
from voice_processing.providers.unnamed_language import configured_speech_language, hint_code, language_to_send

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

    #: The recognition code of ``voice_processing.providers``; "" when the audio itself was refused (#22986).
    code: str = ""


def _refusal_for(code: str) -> RecognitionRefused:
    status, detail = _RECOGNITION_ANSWERS[code]
    refusal = RecognitionRefused(status_code=status, detail=detail)
    refusal.code = code
    return refusal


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


def _voice_turn_language(turn: VoiceTurnLanguage, hint: str) -> str:
    """What the provider is told for a voice turn nobody named a language for (#20113). BLOCKING.

    Only a language the audio decided is sent as the spoken one. Every other is a hint: a provider that detects gets
    none, another gets the first one it takes, so a language it lacks never loses the words.
    """
    registry = speech.get_speech_provider_registry()
    sure = turn.code if turn.source == SPOKEN else ""
    if sure and registry.get_all_providers(sure):
        return sure
    if registry.get_all_providers(speech.AUTO_LANGUAGE):
        return speech.AUTO_LANGUAGE
    carried = turn.code if turn.source == CARRIED else ""
    hints = (carried, configured_speech_language(), hint_code(hint), turn.heard)
    return next((code for code in hints if code and registry.get_all_providers(code)), speech.AUTO_LANGUAGE)


async def _provider_language(wav_path: str, language: str, hint: str, turn: Optional[VoiceTurnLanguage] = None) -> str:
    """What the provider is told: the chosen language, else the one heard; no hint where it detects.

    A voice *turn* was identified already, and is not again.
    """
    if chosen := language.split("-")[0].strip().lower():
        return chosen
    if turn is not None:
        return await asyncio.to_thread(_voice_turn_language, turn, hint)
    heard = await _heard_language(wav_path)
    registry = speech.get_speech_provider_registry()
    if await asyncio.to_thread(registry.get_all_providers, speech.AUTO_LANGUAGE):
        return heard or speech.AUTO_LANGUAGE

    def takes(code: str) -> bool:
        return bool(registry.get_all_providers(code))

    code, source = await asyncio.to_thread(language_to_send, heard, hint, takes)
    if code:
        logger.info("The speech provider is told %s, %s", code, source)
    return code or speech.AUTO_LANGUAGE


async def _send(
    wav_path: str, language: str, hint: str = "", turn: Optional[VoiceTurnLanguage] = None
) -> Tuple[str, str]:
    """``(text, language sent)`` of *wav_path* through the registry, which holds the chosen provider only."""

    await asyncio.to_thread(__import__, "voice_processing.providers.registry_init")  # importing registers
    code = await _provider_language(wav_path, language, hint, turn)
    outcome = await _send_one(wav_path, code, speech.ExternalSession())
    return " ".join(s.text.strip() for s in outcome.segments if s.text.strip()), code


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
        return (await _send(wav_path, language))[0]


def write_samples(path: str, samples: np.ndarray, rate: int) -> None:
    with wave.open(path, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes((np.clip(samples, -1.0, 1.0) * 32767).astype("<i2").tobytes())


async def _samples(
    samples: np.ndarray, rate: int, language: str, hint: str = "", turn: Optional[VoiceTurnLanguage] = None
) -> Tuple[str, str]:
    from media.audio.work_dir import decode_work_dir

    with decode_work_dir() as work_dir:
        path = os.path.join(work_dir, "speech.wav")
        await asyncio.to_thread(write_samples, path, samples, rate)
        return await _send(path, language, hint, turn)


async def samples_text(samples: np.ndarray, rate: int, language: str = "") -> Optional[str]:
    """As :func:`file_text` for mono float *samples* at *rate*."""
    if await chosen_provider() is None:
        return None
    return (await _samples(samples, rate, language))[0]


async def upload_text(
    data: bytes, language: str = "", hint: str = "", turn: Optional[VoiceTurnLanguage] = None
) -> Optional[Tuple[str, str]]:
    """``(text, language sent)`` for the bytes of a file in any supported container; as :func:`file_text`."""
    if await chosen_provider() is None:
        return None
    from autobot_shared.audio_params import STT_SAMPLE_RATE
    from media.audio.decode import UndecodableAudioError, decoded_audio

    try:
        async with decoded_audio(data) as audio:
            if isinstance(audio, str):
                return await _send(audio, language, hint, turn)
            return await _samples(audio, STT_SAMPLE_RATE, language, hint, turn)
    except UndecodableAudioError as exc:
        raise RecognitionRefused(status_code=422, detail=_AUDIO_NOT_READ) from exc


async def clip_result(
    audio: bytes, language: str, hint: str = "", turn: Optional[VoiceTurnLanguage] = None
) -> Optional[dict]:
    """``/voice/transcribe``'s answer from the chosen provider; None when this server is chosen."""
    heard = await upload_text(audio, language, hint, turn)
    if heard is None:
        return None
    from voice_processing.hallucination_filter import is_silence_hallucination

    text, code = heard
    used = language or ("" if code == speech.AUTO_LANGUAGE else code)
    if text and is_silence_hallucination(text, used.split("-")[0] or None):
        text = ""
    return {"text": text, "language": used or "unknown", "confidence": 0.9 if text else 0.0}
