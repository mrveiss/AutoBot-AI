# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A recording longer than a provider takes in one call, cut at quiet points (#24187)."""

from __future__ import annotations

import asyncio
import dataclasses
import os
import wave
from itertools import groupby

from autobot_shared.audio_wav import wav_duration_seconds
from media.audio.chunked_transcription import holds_speech, plan_pieces
from media.audio.recording_energy import measure_wav_levels
from media.audio.wav_reader import open_wav
from media.audio.wav_slices import turn_slice
from services import speech_usage


def spans_to_send(wav_path: str, limit: float) -> list[tuple[float, float]] | None:
    """``(start, end)`` seconds of each piece that holds speech; None when the WAV fits *limit* whole. BLOCKING."""
    try:
        with open_wav(wav_path) as wav:
            seconds = wav_duration_seconds(wav, file_bytes=os.path.getsize(wav_path))
    except (wave.Error, EOFError, OSError):
        return None  # the provider's own answer stands for a file that cannot be measured
    if seconds <= limit:
        return None
    energy = measure_wav_levels(wav_path)
    spans = []
    for first, last in plan_pieces(energy):
        if not holds_speech(energy.levels[first:last]):
            continue
        start, end = first * energy.window_seconds, last * energy.window_seconds
        while start < end:  # the configured piece length may be above the provider's limit
            spans.append((start, min(end, start + limit)))
            start += limit
    return spans


def fits(wav_path: str, limit: float | None) -> bool:
    """True when one call takes the whole WAV. BLOCKING."""
    return not isinstance(limit, (int, float)) or spans_to_send(wav_path, limit) is None


def _at_file_times(heard: list, start: float, end: float) -> list:
    """A piece's segments at their times in the whole file, without the piece's own speaker names.

    A provider names speakers per call, so one name in two pieces need not be one person. Neighbouring segments
    that have both one of its names and word times are joined, so that speakers separated here can still be cut
    in at those times. Every other segment keeps the times the provider gave it.
    """
    placed = []
    for _key, run in groupby(heard, key=lambda s: s.speaker if s.speaker and s.words else id(s)):
        run = list(run)
        words = [{**w, "start": w["start"] + start, "end": w["end"] + start} for s in run for w in s.words or []]
        last = run[-1].end_time
        placed.append(
            dataclasses.replace(
                run[0],
                text=" ".join(s.text.strip() for s in run if s.text.strip()),
                start_time=start + run[0].start_time,
                end_time=min(end, start + last) if last > 0 else end,
                confidence=sum(s.confidence for s in run) / len(run),
                speaker=None,
                words=words or None,
            )
        )
    return placed


def wav_seconds(wav_path: str) -> float | None:
    """The length the WAV's header states; None when it cannot be read from it. BLOCKING."""
    try:
        with open_wav(wav_path) as wav:
            return wav_duration_seconds(wav, file_bytes=os.path.getsize(wav_path)) or None
    except Exception:
        return None  # unknown, not 0; measuring never stops a transcription


async def _ask(provider, path: str, language: str | None) -> list:
    """One call of *provider*; what an external one is sent is recorded (#24516)."""
    if getattr(provider, "is_external", False) is not True:
        return await provider.transcribe(path, language) or []
    steps = getattr(provider, "sends_per_request", 1)  # a stand-in provider need not declare it
    call = speech_usage.SpeechCall(
        speech_usage.RECOGNITION,
        provider.provider_name,
        seconds=await asyncio.to_thread(wav_seconds, path),
        sends_per_request=steps if isinstance(steps, int) else 1,
    )
    with speech_usage.metered(call):
        return await provider.transcribe(path, language) or []


async def transcribe_within_limit(provider, audio_path: str, language: str | None) -> list:
    """``provider.transcribe``, in pieces when the file is longer than one call of it takes.

    A piece that fails fails the whole file; the provider confirms the choice again before each piece is sent.
    """
    limit = getattr(provider, "max_audio_seconds", None)
    if not isinstance(limit, (int, float)):
        return await _ask(provider, audio_path, language)
    spans = await asyncio.to_thread(spans_to_send, audio_path, limit)
    if spans is None:
        return await _ask(provider, audio_path, language)
    segments = []
    for start, end in spans:
        piece = turn_slice(audio_path, start, end)
        path, _rms = await asyncio.to_thread(piece.__enter__)
        try:
            heard = await _ask(provider, path, language)
        finally:
            await asyncio.to_thread(piece.__exit__, None, None, None)
        segments.extend(_at_file_times(heard, start, end))
    return segments
