# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Transcribe a long recording piece by piece with the one pinned pipeline (#23678).

One inference over an hour of audio holds the shared Whisper lock (live voice waits behind it), takes memory
in proportion to the length, and lets one click vouch for an hour of silence. So the decoded WAV is cut at
quiet points into bounded pieces; each is checked for speech energy, transcribed and filtered on its own, and
the lock is released in between.
"""

import asyncio
import threading
from typing import Any, Callable

import numpy as np

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from media.audio import pipeline
from media.audio.recording_energy import AudioEnergy
from media.audio.wav_slices import turn_slice
from voice_processing.hallucination_filter import SILENCE_RMS_THRESHOLD

logger = get_logger(__name__)

#: Fewest windows (about two seconds) over which "steady" can be told apart from one spoken word.
_MIN_WINDOWS_FOR_STEADINESS = 20

#: Percentile of a piece's window levels that stands for its background.
_BACKGROUND_PERCENTILE = 10

#: ``(text, peak_rms) -> text to keep``.
Keep = Callable[[str, float], str]


class _Abandoned(Exception):
    """The caller stopped waiting before this piece reached the model."""


def plan_pieces(energy: AudioEnergy) -> list[tuple[int, int]]:
    """``(first, last)`` window indexes of each piece, cut at the quietest window before each boundary."""
    size = max(1, round(float(env("AUTOBOT_KB_AUDIO_CHUNK_SECONDS")) / energy.window_seconds))
    search = round(float(env("AUTOBOT_KB_AUDIO_CUT_SEARCH_SECONDS")) / energy.window_seconds)
    search = min(max(1, search), size - 1) if size > 1 else 0
    pieces, first, total = [], 0, len(energy.levels)
    while total - first > size:
        low = first + size - search
        cut = low + int(np.argmin(energy.levels[low : first + size])) if search else first + size
        pieces.append((first, cut))
        first = cut
    if total > first:
        pieces.append((first, total))
    return pieces


def holds_speech(levels: np.ndarray) -> bool:
    """False for silence, and for a level flat enough to be steady noise rather than speech."""
    if not levels.size or levels.max() < SILENCE_RMS_THRESHOLD:
        return False
    ratio = float(env("AUTOBOT_KB_AUDIO_MIN_DYNAMIC_RATIO"))
    if ratio <= 0 or levels.size < _MIN_WINDOWS_FOR_STEADINESS:
        return True
    return bool(levels.max() >= ratio * np.percentile(levels, _BACKGROUND_PERCENTILE))


def _run_piece(
    pipe: Any, wav_path: str, span: tuple[float, float], language: str, stop: threading.Event, started: Callable
) -> tuple[str, float]:
    """Transcribe one stretch of *wav_path*. BLOCKING; owns its slice file until the model is done."""

    def model(inputs: Any, **kwargs: Any) -> Any:  # called with the shared Whisper lock held
        if stop.is_set():
            raise _Abandoned
        started()
        return pipe(inputs, **kwargs)

    with turn_slice(wav_path, *span) as (path, rms):
        return pipeline.transcribe_path(model, path, language=language, timestamps=True).text, rms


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
        asyncio.to_thread(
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


async def transcribe_in_pieces(
    wav_path: str, energy: AudioEnergy, *, language: str, piece_timeout: float, keep: Keep
) -> str | None:
    """The transcript of *wav_path*, piece by piece; None when the model cannot load.

    Raises ``asyncio.TimeoutError`` when a piece overruns; no later piece is started then, or after a cancel.
    """
    pipe = await asyncio.to_thread(pipeline.get_whisper_pipeline)
    if pipe is None:
        return None
    texts = []
    for first, last in plan_pieces(energy):
        span = (first * energy.window_seconds, last * energy.window_seconds)
        if not holds_speech(energy.levels[first:last]):
            logger.info("No speech-level energy between %.1fs and %.1fs; not transcribed", *span)
            continue
        text, rms = await _bounded_piece(pipe, wav_path, span, language, piece_timeout)
        if text := keep(text.strip(), rms):
            texts.append(text)
    return " ".join(texts)
