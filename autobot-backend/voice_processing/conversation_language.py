# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one language of a voice turn (#20113): the transcript, the reply and its speech all use it.

A language the person named is taken as it is. Otherwise the audio is identified on this server, with the speech
model that is already here; it never leaves for this and nothing is downloaded. Where the clip is long enough and
the guess sure enough, that is the turn's language. Else it is the one of the last voice turn, else the one set for
speech, else the page's. Identification never fails a turn: when it cannot run, the turn goes on without it.

The two thresholds have not been measured.
"""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass

from autobot_shared.audio_params import STT_SAMPLE_RATE
from autobot_shared.audio_wav import wav_duration_seconds
from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
from voice_processing.providers.unnamed_language import configured_speech_language, hint_code

logger = get_logger(__name__)

#: Where a turn's language came from, as the transcribe answer says it. The page adds ``named`` for the
#: browser's recogniser, which is told a language and hears nothing else.
SPOKEN, CARRIED, PREFERENCE, NAMED = "spoken", "carried", "preference", "named"


@dataclass(frozen=True)
class VoiceTurnLanguage:
    """A turn's language and what the recogniser is told."""

    code: str = ""  # "" when nothing says: the turn goes on as one without a language
    source: str = ""
    heard: str = ""  # the audio's most likely language, below the thresholds included
    recognise_as: str = ""

    def fields(self) -> dict:
        """The fields the transcribe answer gains; none that say nothing."""
        said = {"turn_language": self.code, "turn_language_source": self.source, "turn_language_heard": self.heard}
        return {key: value for key, value in said.items() if value}


def _wav_seconds(path: str) -> float:
    from media.audio.wav_reader import open_wav

    with open_wav(path) as wav:
        return wav_duration_seconds(wav, file_bytes=os.path.getsize(path))


async def _identify(audio: bytes) -> tuple[str, float, float]:
    """``(language, probability, seconds)`` of *audio*; ``("", 0.0, 0.0)`` when no model here can be asked."""
    # Function-local: the media package import chain is not inert.
    from media.audio import pipeline, recorded_model

    if pipeline.loaded_whisper_pipeline() is None and not recorded_model.installed(pipeline.WHISPER_MODEL):
        return "", 0.0, 0.0  # asking would download the model
    from media.audio.decode import decoded_audio
    from media.audio.work_dir import decode_work_dir
    from voice_processing.by_choice import write_samples
    from voice_processing.language_detection import LanguageDetectionService

    async with decoded_audio(audio) as clip:
        with decode_work_dir() as work_dir:
            path = clip if isinstance(clip, str) else os.path.join(work_dir, "speech.wav")
            if not isinstance(clip, str):
                await asyncio.to_thread(write_samples, path, clip, STT_SAMPLE_RATE)
            detected = await LanguageDetectionService().detect(path)
            if detected is None or not detected.guess:
                return "", 0.0, 0.0
            return detected.guess, detected.confidence or 0.0, await asyncio.to_thread(_wav_seconds, path)


async def _heard(audio: bytes) -> tuple[str, float, float]:
    """As :func:`_identify`; a failure is logged once and counts as nothing heard."""
    try:
        return await _identify(audio)
    except Exception as exc:  # noqa: BLE001 - identification never fails a turn
        message = "The language of a voice turn could not be identified: %s"
        log_once(logger, logging.WARNING, "voice-turn-language", message, type(exc).__name__)
        return "", 0.0, 0.0


def _unheard(previous: str, hint: str) -> tuple[str, str]:
    """``(language, source)`` when the audio did not decide. BLOCKING: reads the speech setting."""
    if carried := hint_code(previous):
        return carried, CARRIED
    code = configured_speech_language() or hint_code(hint)
    return (code, PREFERENCE) if code else ("", "")


def _model_takes(code: str) -> bool:
    """False when the loaded speech model lists its languages and *code* is not one: naming it would fail."""
    from media.audio.pipeline import loaded_whisper_pipeline

    config = getattr(getattr(loaded_whisper_pipeline(), "model", None), "generation_config", None)
    listed = getattr(config, "lang_to_id", None)
    return not listed or f"<|{code}|>" in listed


async def turn_language(audio: bytes, language: str, previous: str, hint: str) -> VoiceTurnLanguage:
    """The language of the voice turn in *audio*.

    *language* is the one the person named (nothing is identified then), *previous* the one of the chat's last
    voice turn, *hint* the page's. A carried or preferred language is given to this server's recogniser only where it
    could identify at all; where it could not, recognition runs as it does without this. An external provider gets
    such a language as a hint only (``by_choice``).
    """
    if language:
        return VoiceTurnLanguage(hint_code(language), NAMED, "", language)
    heard, confidence, seconds = await _heard(audio)
    long_enough = seconds >= env("AUTOBOT_VOICE_TURN_LANGUAGE_MIN_SECONDS")
    if heard and long_enough and confidence >= env("AUTOBOT_VOICE_TURN_LANGUAGE_MIN_CONFIDENCE"):
        return VoiceTurnLanguage(heard, SPOKEN, heard, heard)
    code, source = await asyncio.to_thread(_unheard, previous, hint)
    told = code if code and heard and _model_takes(code) else ""
    return VoiceTurnLanguage(code, source, heard, told)
