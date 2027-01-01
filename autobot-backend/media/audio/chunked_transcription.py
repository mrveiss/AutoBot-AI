# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Transcribe a long recording piece by piece with the one pinned pipeline (#23678).

One inference over an hour of audio holds the shared Whisper lock (live voice waits behind it), takes memory
in proportion to the length, and lets one click vouch for an hour of silence. So the decoded WAV is cut at
quiet points into bounded pieces; each is checked against the silence floor, transcribed and filtered on its own,
and the lock is released in between. Stretches that yield no text are reported, never dropped silently.

Any audio longer than one piece takes the same cut, whoever asks (#24558): see :func:`by_the_piece`.
"""

import asyncio
import os
import sys
import threading
import wave
from dataclasses import dataclass
from typing import Any, Callable

import numpy as np

from autobot_shared.audio_wav import wav_duration_seconds
from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from media.audio import engine_turns, model_idle, pipeline
from media.audio.model_load import in_speech_thread, load_model_for_recording
from media.audio.recording_energy import AudioEnergy, measure_sample_levels, measure_wav_levels
from media.audio.speech_input import read_wav
from media.audio.wav_reader import open_wav
from media.audio.wav_slices import turn_slice
from voice_processing.hallucination_filter import SILENCE_RMS_THRESHOLD, is_silence_hallucination

logger = get_logger(__name__)

#: A final piece shorter than this joins the one before it (never more than half a piece).
_MIN_TAIL_SECONDS = 2.0

#: ``(text, peak_rms) -> text to keep``.
Keep = Callable[[str, float], str]


class SpeechModelNotLoadedError(RuntimeError):
    """The speech model could not be loaded, so nothing was transcribed."""


class _Abandoned(Exception):
    """The caller stopped waiting before this piece reached the model."""


@dataclass(frozen=True)
class PieceTranscript:
    """The text of a recording, and the ``(start, end)`` seconds in which no speech was found."""

    text: str
    no_speech: tuple[tuple[float, float], ...] = ()
    #: The language the model was given though nobody chose it: that of its own model, else "".
    given_language: str = ""

    def no_speech_text(self) -> str:
        """``"12:30-13:00, ..."`` (no words, so every locale can show it); ``""`` when nothing is missing."""
        return ", ".join(f"{_clock(start)}-{_clock(end)}" for start, end in self.no_speech)


def _clock(seconds: float) -> str:
    hours, rest = divmod(int(seconds), 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def piece_seconds() -> float:
    """The longest piece really used: the piece length, never over what may be decoded whole (#24185)."""
    return min(float(env("AUTOBOT_KB_AUDIO_CHUNK_SECONDS")), float(env("AUTOBOT_AUDIO_DECODE_MAX_SECONDS")))


def longest_call_seconds() -> float:
    """The most audio one call holds the engine for: a piece, and the short tail :func:`plan_pieces` may join."""
    piece = piece_seconds()
    return min(piece + min(_MIN_TAIL_SECONDS, piece / 2), float(env("AUTOBOT_AUDIO_DECODE_MAX_SECONDS")))


def _windows(seconds: float, window_seconds: float) -> int:
    """Whole windows that fit in *seconds*, at least one."""
    return max(1, int(min(seconds / window_seconds + 1e-9, sys.maxsize)))  # a limit may be set to "inf"


def plan_pieces(energy: AudioEnergy) -> list[tuple[int, int]]:
    """``(first, last)`` window indexes of each piece, cut at the quietest window before each boundary.

    The search covers at most half a piece, so a wide setting cannot shrink pieces to single windows.
    """
    size = _windows(piece_seconds(), energy.window_seconds)
    search = round(float(env("AUTOBOT_KB_AUDIO_CUT_SEARCH_SECONDS")) / energy.window_seconds)
    search = min(max(1, search), size // 2)
    pieces, first, total = [], 0, len(energy.levels)
    while total - first > size:
        low = first + size - search
        cut = low + int(np.argmin(energy.levels[low : first + size])) if search else first + size
        pieces.append((first, cut))
        first = cut
    if total > first:
        pieces.append((first, total))
    longest = _windows(float(env("AUTOBOT_AUDIO_DECODE_MAX_SECONDS")), energy.window_seconds)
    shortest = min(round(_MIN_TAIL_SECONDS / energy.window_seconds), size // 2)
    return _merge_short_tail(pieces, shortest, longest)


def _merge_short_tail(pieces: list[tuple[int, int]], shortest: int, longest: int) -> list[tuple[int, int]]:
    """*pieces*, with a final one under *shortest* windows joined to its predecessor, up to *longest* together."""
    if len(pieces) > 1 and pieces[-1][1] - pieces[-1][0] < shortest and pieces[-1][1] - pieces[-2][0] <= longest:
        return pieces[:-2] + [(pieces[-2][0], pieces[-1][1])]
    return pieces


def long_recording_spans(wav_path: str) -> list[tuple[float, float]] | None:
    """``(start, end)`` seconds of each piece of a mono 16-bit WAV too long to take whole; None otherwise. BLOCKING."""
    try:
        with open_wav(wav_path) as wav:
            plain = wav.getnchannels() == 1 and wav.getsampwidth() == 2
            seconds = wav_duration_seconds(wav, file_bytes=os.path.getsize(wav_path))
    except (wave.Error, EOFError, OSError):
        return None
    if not plain or seconds <= float(env("AUTOBOT_AUDIO_DECODE_MAX_SECONDS")):
        return None
    energy = measure_wav_levels(wav_path)
    window = energy.window_seconds
    return [(first * window, last * window) for first, last in plan_pieces(energy)]


def holds_speech(levels: np.ndarray) -> bool:
    """False only below the silence floor: anything louder goes to the model and the hallucination filter."""
    return bool(levels.size) and bool(levels.max() >= SILENCE_RMS_THRESHOLD)


def _add_gap(gaps: list[tuple[float, float]], span: tuple[float, float]) -> None:
    """Record *span* as holding no speech, joined to the previous stretch when they touch."""
    if gaps and gaps[-1][1] == span[0]:
        gaps[-1] = (gaps[-1][0], span[1])
    else:
        gaps.append(span)


def _run_piece(
    pipe: Any, wav_path: str, span: tuple[float, float], language: str, stop: threading.Event, started: Callable
) -> tuple[str, float]:
    """Transcribe one stretch of *wav_path*. BLOCKING; owns its slice file until the model is done."""

    def holding() -> None:  # called with the shared Whisper lock held
        if stop.is_set():
            raise _Abandoned
        started()

    with turn_slice(wav_path, *span) as (path, rms), engine_turns.as_piece():
        heard = pipeline.transcribe_path(pipe, path, language=language, timestamps=True, before=holding)
        return heard.text, rms


async def _wait_for_model(task: asyncio.Task, started: asyncio.Event) -> None:
    """Until the piece holds the model (or has already finished), within the lock-wait limit."""
    waiter = asyncio.ensure_future(started.wait())
    try:
        done, _ = await asyncio.wait(
            {task, waiter},
            timeout=float(env("AUTOBOT_KB_AUDIO_LOCK_WAIT_SECONDS")),
            return_when=asyncio.FIRST_COMPLETED,
        )
    finally:
        waiter.cancel()
    if not done:
        raise asyncio.TimeoutError("Timed out waiting for the speech model")


async def _bounded_piece(
    pipe: Any, wav_path: str, span: tuple[float, float], language: str, timeout: float
) -> tuple[str, float]:
    """:func:`_run_piece` in a thread, with *timeout* counted from the moment the model is held."""
    loop, started, stop = asyncio.get_running_loop(), asyncio.Event(), threading.Event()
    task = asyncio.ensure_future(
        in_speech_thread(
            _run_piece, pipe, wav_path, span, language, stop, lambda: loop.call_soon_threadsafe(started.set)
        )
    )
    try:
        await _wait_for_model(task, started)
        return await asyncio.wait_for(asyncio.shield(task), timeout)
    except BaseException:
        # A running thread cannot be killed: it finishes on its own slice file, a queued one never starts.
        stop.set()
        task.add_done_callback(lambda done: done.cancelled() or done.exception())
        raise


async def _load_model(language: str = "") -> Any | None:
    """The pinned pipeline for a recorded file, or None when it cannot load or its load stopped moving (#23783).

    The model of *language* (#20110), else the recorded-file one when set and it fits (#23664), else the live one.
    Loading (a first download included) holds the pipeline's load lock, never the inference lock.
    """
    try:
        pipe, choice = await load_model_for_recording(language)
    except pipeline.SpeechModelStalledError:
        return None
    if choice.note:
        logger.warning("Recording transcribed with %s, not the wanted model: %s", choice.model_id, choice.note)
    return pipe


async def transcribe_in_pieces(
    wav_path: str, energy: AudioEnergy, *, language: str, piece_timeout: float, keep: Keep, model_language: str = ""
) -> PieceTranscript | None:
    """The transcript of *wav_path*, piece by piece; None when the model cannot load.

    Raises ``asyncio.TimeoutError`` when a piece overruns; no later piece is started then, or after a cancel.
    """
    pipe = await _load_model(model_language or language)
    if pipe is None:
        return None
    from media.audio.recorded_model import is_own_model  # it loads the audio stack

    given = model_language if not language and is_own_model(pipe, model_language) else ""
    texts, gaps = [], []
    with model_idle.in_use(pipe):  # not released between two pieces (#20097)
        for first, last in plan_pieces(energy):
            span = (first * energy.window_seconds, last * energy.window_seconds)
            text = ""
            if holds_speech(energy.levels[first:last]):
                heard, rms = await _bounded_piece(pipe, wav_path, span, language or given, piece_timeout)
                text = keep(heard.strip(), rms)
            if text:
                texts.append(text)
            else:
                logger.info("No speech found between %.1fs and %.1fs", *span)
                _add_gap(gaps, span)
    return PieceTranscript(" ".join(texts), tuple(gaps), given)


def in_pieces(wav_path: str, hear: Callable[[Any], Any]) -> Any:
    """The transcript of a WAV too long to take whole: *hear* gets one piece's samples at a time. BLOCKING.

    The answer is what *hear* returns, with the texts joined and the chunk times on the recording's clock.
    """

    def piece(start: float, end: float) -> Any:
        with turn_slice(wav_path, start, end) as (path, _rms):
            return hear(read_wav(path))

    return _joined(measure_wav_levels(wav_path), piece)


def by_the_piece(inputs: Any, hear: Callable[[Any], Any]) -> Any:
    """*hear* of a model's *inputs*: whole, or piece by piece when their samples are more than one call takes."""
    if not isinstance(inputs, dict):
        return hear(inputs)
    samples, rate = inputs["raw"], inputs["sampling_rate"]
    if len(samples) <= longest_call_seconds() * rate:
        return hear(inputs)

    def piece(start: float, end: float) -> Any:
        return hear({"raw": samples[round(start * rate) : round(end * rate)], "sampling_rate": rate})

    return _joined(measure_sample_levels(samples, rate), piece)


def _joined(energy: AudioEnergy, hear_stretch: Callable[[float, float], Any]) -> Any:
    """One transcription of the pieces of *energy*, with the times on the recording's clock.

    Only a piece without any sound is left out. The silence floor is not asked: speech recorded at a low level is
    below it, and a recording heard in one call loses nothing to it (#24558).
    """
    texts, chunks, language = [], [], "unknown"
    for first, last in plan_pieces(energy):
        if not np.any(energy.levels[first:last]):
            continue
        start, end = first * energy.window_seconds, last * energy.window_seconds
        with engine_turns.as_piece():
            heard = hear_stretch(start, end)
        texts.append(heard.text)
        chunks.extend(_shifted(chunk, start, end) for chunk in heard.chunks)
        language = heard.language if language == "unknown" else language
    return pipeline.WhisperTranscription(" ".join(filter(None, texts)), language, chunks)


def _shifted(chunk: dict, start: float, end: float) -> dict:
    begins, ends = chunk.get("timestamp") or (None, None)
    times = (start if begins is None else start + begins, end if ends is None else start + ends)
    return {**chunk, "timestamp": times}


async def transcribe_long_recording(
    wav_path: str, *, language: str, model_language: str = ""
) -> tuple[PieceTranscript, float]:
    """``(transcript, seconds)`` of the WAV of a long upload, silence hallucinations left out (#23731).

    No limit on the whole: each piece has its own inference budget.
    """
    energy = await asyncio.to_thread(measure_wav_levels, wav_path)
    transcript = await transcribe_in_pieces(
        wav_path,
        energy,
        language=language,
        model_language=model_language,
        piece_timeout=pipeline.inference_budget_seconds(piece_seconds()),
        keep=lambda text, rms: "" if is_silence_hallucination(text, language or None, rms=rms) else text,
    )
    if transcript is None:
        raise SpeechModelNotLoadedError("Voice processing unavailable: the Whisper pipeline could not be loaded.")
    return transcript, energy.seconds
