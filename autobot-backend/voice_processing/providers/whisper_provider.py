# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Local Whisper Speech Provider

The default transcriber when no cloud speech key is configured: the ONE pinned,
integrity-verified Whisper pipeline (``media.audio.pipeline``) behind the
``SpeechProvider`` interface. Issue #17778.
"""

from typing import List, Optional

from autobot_shared.audio_params import STT_SAMPLE_RATE
from autobot_shared.logging_manager import get_logger
from media.audio.decode import decode_audio_bytes
from media.audio.pipeline import (
    TranscriptionEngineHung,
    WhisperTranscription,
    get_whisper_pipeline,
    run_inference,
    transcribe_path,
    whisper_dependency_failed,
    whisper_loadable,
)
from media.audio.recorded_model import for_recording, note_used, recorded_pipeline
from voice_processing.hallucination_filter import is_silence_hallucination, peak_window_rms
from voice_processing.providers import AUTO_LANGUAGE, ProviderUnavailable, SpeechProvider, TranscriptSegment
from voice_processing.providers.generic_provider import GENERIC_LANGUAGES
from voice_processing.providers.word_segments import group_text, group_words, words_of

logger = get_logger(__name__)

#: Same convention as ``POST /voice/transcribe`` (0.9 when there is text): the
#: HF pipeline reports no confidence, so one engine reports one number everywhere.
WHISPER_TEXT_CONFIDENCE = 0.9


class WhisperUnavailableError(RuntimeError):
    """The pinned Whisper pipeline could not be loaded (a failure, not "no speech")."""


def _chunk_times(chunk: dict) -> tuple[float, float]:
    """(start, end) of a pipeline chunk; the last chunk's end may be None -> its start."""
    start, end = chunk.get("timestamp") or (0.0, None)
    start = float(start or 0.0)
    return start, float(end) if end is not None else start


def _segments_from(result: WhisperTranscription, language: str) -> List[TranscriptSegment]:
    """One TranscriptSegment per timestamped chunk; a single untimed one if there are none."""
    lang = language or result.language
    segments = []
    for chunk in result.chunks:
        text = (chunk.get("text") or "").strip()
        if text:
            start, end = _chunk_times(chunk)
            segments.append(TranscriptSegment(text, start, end, WHISPER_TEXT_CONFIDENCE, language=lang))
    if not segments:
        segments.append(TranscriptSegment(result.text, 0.0, 0.0, WHISPER_TEXT_CONFIDENCE, language=lang))
    return segments


def _word_segments(result: WhisperTranscription, language: str) -> List[TranscriptSegment]:
    """Segments built from word chunks, each keeping its words; no timed word means chunk handling."""
    groups = group_words(words_of(result.chunks))
    if not groups:
        return _segments_from(result, language)
    lang = language or result.language
    return [
        TranscriptSegment(
            group_text(group),
            group[0]["start"],
            group[-1]["end"],
            WHISPER_TEXT_CONFIDENCE,
            language=lang,
            words=[{key: w[key] for key in ("word", "start", "end")} for w in group],
        )
        for group in groups
    ]


class WhisperProvider(SpeechProvider):
    """Speech provider backed by the local pinned Whisper pipeline."""

    def __init__(self, *, word_times: bool = False) -> None:
        self._word_times = word_times

    def is_available(self) -> bool:
        """Cheap probe (never loads the model, safe on the event loop)."""
        return whisper_loadable()

    async def transcribe(self, audio_path: str, language: Optional[str] = None) -> List[TranscriptSegment]:
        """Transcribe *audio_path* with real chunk timestamps; [] means the audio had no speech.

        Raises :class:`WhisperUnavailableError` when the model could not be loaded, so the
        registry records a failure instead of a genuine empty transcript.

        The model load and the inference both run in a worker thread, so a caller's
        ``asyncio.wait_for`` can time out instead of being stuck behind them.
        """
        hint = "" if language == AUTO_LANGUAGE else (language or "")  # #22302: auto = no hint, Whisper detects
        return await run_inference(self._transcribe_blocking, audio_path, hint)

    def _transcribe_blocking(self, audio_path: str, language: str) -> List[TranscriptSegment]:
        """Load (first use) and run Whisper with ``return_timestamps=True`` (any length)."""
        pipe, choice = recorded_pipeline(get_whisper_pipeline)
        if pipe is None and whisper_dependency_failed():
            raise ProviderUnavailable("Whisper's transformers dependency failed to import")
        if pipe is None:
            raise WhisperUnavailableError("Whisper pipeline could not be loaded")
        result, worded = self._run(pipe, audio_path, language)
        note_used(choice)
        if not result.text or self._is_phantom(result.text, audio_path, language):
            return []
        return _word_segments(result, language) if worded else _segments_from(result, language)

    def _run(self, pipe: object, audio_path: str, language: str) -> tuple[WhisperTranscription, bool]:
        """``(result, has_word_chunks)``; a model that cannot time words falls back to chunk times."""
        if self._word_times and for_recording():
            try:
                return transcribe_path(pipe, audio_path, language=language, words=True), True
            except TranscriptionEngineHung:
                raise
            except (ValueError, AttributeError, IndexError, KeyError) as exc:
                logger.warning("Word times unavailable (%s); using segment times", type(exc).__name__)
        return transcribe_path(pipe, audio_path, language=language, timestamps=True), False

    @staticmethod
    def _is_phantom(text: str, audio_path: str, language: str) -> bool:
        """Silence-hallucination gate, with the peak RMS of the audio like VoiceProcessor (#13104)."""
        with open(audio_path, "rb") as fh:
            samples = decode_audio_bytes(fh.read())
        rms = peak_window_rms(samples, STT_SAMPLE_RATE)
        return is_silence_hallucination(text, language or None, rms=rms)

    @property
    def provider_name(self) -> str:
        """Display name: local Whisper with its weights pinned to a revision."""
        return "Whisper (local, pinned)"

    @property
    def supported_languages(self) -> List[str]:
        """Languages Whisper is registered for: the ones the generic provider covers."""
        return list(GENERIC_LANGUAGES)
