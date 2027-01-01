# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Language Detection Service

Decides the spoken language of an uploaded recording for speech-provider routing (MVA-2185).

The audio decides (#22302). Whisper's own language identification runs over 30 s from the first sound with the
model the transcriber already loads. A filename language token only breaks the tie when that guess is below
``AUTOBOT_TRANSCRIBER_LANGUAGE_ID_MIN_CONFIDENCE``. Uncertain audio with no token in its name is routed as
:data:`AUTO_LANGUAGE`, so Whisper transcribes it with no hint instead of a forced default. The default
language applies only when the audio could not be heard at all. Audio without speech names no language: the filename
token decides, else AUTO. Every decision the audio did not make is marked uncertain.
"""

import os
import re
from dataclasses import dataclass
from typing import Optional

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from autobot_shared.pinned_model_registry import ModelIntegrityError
from media.audio.pipeline import (
    NOTHING_HEARD,
    LanguageGuess,
    TranscriptionEngineHung,
    get_whisper_pipeline,
    identify_language_path,
    run_inference,
)
from voice_processing.providers import AUTO_LANGUAGE

logger = get_logger(__name__)

# Short language codes, matched per whole filename token rather than as a raw
# substring. Issue #13162: the previous "_lv_" / "_en_" substring test required a
# separator on BOTH sides, so the most common real-world spellings — a trailing
# code before the extension such as "audio_LV.wav" or "meeting_EN.wav", and a
# leading code such as "lv_recording.wav" — were never recognised and the caller
# silently fell back to English. Token matching also keeps a bare code from
# firing inside an unrelated word ("envelope.wav" must not read as English).
_LANGUAGE_CODE_TOKENS: dict = {
    "lv": frozenset({"lv", "lat", "latvian", "latviesu"}),
    "en": frozenset({"en", "eng", "english"}),
}

# Unambiguous full language names, still matched as substrings so a filename that
# runs the name together with other text ("myenglishnotes.wav") keeps working.
_LANGUAGE_NAME_SUBSTRINGS: dict = {
    "lv": ("latvian", "latviešu", "latviesu"),
    "en": ("english",),
}

_FILENAME_TOKEN_SPLIT = re.compile(r"[^a-z0-9]+")

#: Where a decision came from: the audio itself, a filename token (tie-break), or the configured default.
SOURCE_AUDIO = "audio"
SOURCE_FILENAME = "filename"
SOURCE_DEFAULT = "default"


@dataclass(frozen=True)
class DetectedLanguage:
    """The language a recording is routed in, and what the audio itself said about it."""

    code: str  # BCP-47 code to route on, or AUTO_LANGUAGE: Whisper detects the language itself
    source: str  # SOURCE_AUDIO, SOURCE_FILENAME or SOURCE_DEFAULT
    guess: Optional[str] = None  # the audio's most likely language, below the threshold included
    confidence: Optional[float] = None  # that guess's probability; None when the audio was not heard

    @property
    def uncertain(self) -> bool:
        """True when the audio did not decide the language: a filename token, the default, or nothing did."""
        return self.source != SOURCE_AUDIO or self.code == AUTO_LANGUAGE


def _filename_tokens(filename: str) -> set:
    """Split a filename into lowercase alphanumeric tokens.

    ``"meeting_EN.wav"`` -> ``{"meeting", "en", "wav"}``.
    """
    return {token for token in _FILENAME_TOKEN_SPLIT.split(filename.lower()) if token}


def filename_language(filename: str) -> Optional[str]:
    """The language a filename names by token or full name, or None. A tie-break hint, never the decision."""
    lowered = filename.lower()
    tokens = _filename_tokens(filename)
    for lang_code, code_tokens in _LANGUAGE_CODE_TOKENS.items():
        names = _LANGUAGE_NAME_SUBSTRINGS[lang_code]
        if tokens & code_tokens or any(name in lowered for name in names):
            return lang_code
    return None


def decide_language(guess: Optional[LanguageGuess], hint: Optional[str]) -> DetectedLanguage:
    """A confident audio guess wins; below the threshold the filename decides; with neither, AUTO.

    Below the threshold a filename token wins even when it contradicts the guess. The uploader named the
    language, and an uncertain guess is no better evidence than that.
    """
    if guess == NOTHING_HEARD:
        return DetectedLanguage(hint, SOURCE_FILENAME) if hint else DetectedLanguage(AUTO_LANGUAGE, SOURCE_AUDIO)
    if guess is not None and guess.confidence >= env("AUTOBOT_TRANSCRIBER_LANGUAGE_ID_MIN_CONFIDENCE"):
        return DetectedLanguage(guess.code, SOURCE_AUDIO, guess.code, guess.confidence)
    heard = (guess.code, guess.confidence) if guess is not None else (None, None)
    if hint:
        return DetectedLanguage(hint, SOURCE_FILENAME, *heard)
    if guess is not None:
        return DetectedLanguage(AUTO_LANGUAGE, SOURCE_AUDIO, *heard)
    return DetectedLanguage(env("AUTOBOT_TRANSCRIBER_DEFAULT_LANGUAGE"), SOURCE_DEFAULT)


def _hear_blocking(audio_path: str) -> Optional[LanguageGuess]:
    """Load Whisper (first use) and identify the language of *audio_path*; None when it cannot run."""
    pipe = get_whisper_pipeline()
    return None if pipe is None else identify_language_path(pipe, audio_path)


class LanguageDetectionService:
    """Decides the spoken language of an audio file from the audio itself."""

    async def detect(self, audio_path: str, filename_hint: Optional[str] = None) -> Optional[DetectedLanguage]:
        """The routing decision for *audio_path*; None when the file does not exist.

        *filename_hint* is the uploaded name (the audio itself is usually a renamed temp file).
        """
        if not os.path.exists(audio_path):
            logger.error("Audio file not found: %s", audio_path)
            return None
        hint = filename_language(filename_hint or os.path.basename(audio_path))
        detected = decide_language(await self._hear(audio_path), hint)
        logger.info(
            "Language %s (source=%s, uncertain=%s, heard=%s p=%s, filename=%s)",
            detected.code,
            detected.source,
            detected.uncertain,
            detected.guess,
            None if detected.confidence is None else round(detected.confidence, 3),
            hint,
        )
        return detected

    @staticmethod
    async def _hear(audio_path: str) -> Optional[LanguageGuess]:
        """Whisper's guess off the event loop; a model that cannot run is logged and treated as not heard."""
        try:
            return await run_inference(_hear_blocking, audio_path)
        except (ModelIntegrityError, TranscriptionEngineHung):
            raise  # a tampered model or a hung engine is never degraded into "not heard" (#17778, #23121)
        except Exception:
            logger.warning("Language identification could not run on %s", audio_path, exc_info=True)
            return None


# Singleton instance
_language_detection_service: Optional[LanguageDetectionService] = None


async def detect_audio_language(audio_path: str, filename_hint: Optional[str] = None) -> Optional[DetectedLanguage]:
    """Decide the spoken language of *audio_path* via the singleton service (see :class:`DetectedLanguage`)."""
    return await get_language_detection_service().detect(audio_path, filename_hint)


def get_language_detection_service() -> LanguageDetectionService:
    """Get or create language detection service singleton."""
    global _language_detection_service
    if _language_detection_service is None:
        _language_detection_service = LanguageDetectionService()
    return _language_detection_service
