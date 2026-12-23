# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Speaker turns: join neighbours, find overlap, split a segment at speaker changes, cut a turn's audio (#23662)."""

import contextlib
import tempfile
import wave
from dataclasses import replace
from pathlib import Path
from typing import Iterator

import numpy as np

from media.audio.diarization_service import SpeakerSegment
from voice_processing.hallucination_filter import peak_window_rms
from voice_processing.providers import TranscriptSegment


def join_turns(turns: list[SpeakerSegment], *, max_gap: float, max_seconds: float) -> list[SpeakerSegment]:
    """Join neighbouring turns of one speaker, never past *max_seconds*, so segments stay readable."""
    joined: list[SpeakerSegment] = []
    for turn in sorted(turns, key=lambda t: (t.start_time, t.end_time)):
        last = joined[-1] if joined else None
        if last is not None and last.speaker_label == turn.speaker_label:
            end = max(last.end_time, turn.end_time)
            if turn.start_time - last.end_time <= max_gap and end - last.start_time <= max_seconds:
                joined[-1] = SpeakerSegment(last.speaker_label, last.start_time, end)
                continue
        joined.append(turn)
    return joined


def _shared_seconds(start: float, end: float, other_start: float, other_end: float) -> float:
    return max(0.0, min(end, other_end) - max(start, other_start))


def overlap_regions(turns: list[SpeakerSegment]) -> list[tuple[float, float]]:
    """The stretches where two different speakers talk at once."""
    ordered = sorted(turns, key=lambda t: t.start_time)
    regions: list[tuple[float, float]] = []
    for index, turn in enumerate(ordered):
        for other in ordered[index + 1 :]:
            if other.start_time >= turn.end_time:
                break
            if other.speaker_label != turn.speaker_label:
                regions.append((other.start_time, min(turn.end_time, other.end_time)))
    return regions


def is_overlapping(start: float, end: float, regions: list[tuple[float, float]], min_seconds: float) -> bool:
    return sum(_shared_seconds(start, end, a, b) for a, b in regions) >= min_seconds


def speaker_of(start: float, end: float, turns: list[SpeakerSegment], fallback: str) -> str:
    """The label with the most time inside ``[start, end]``; *fallback* when no turn touches it."""
    best_label, best = fallback, 0.0
    for turn in turns:
        shared = _shared_seconds(start, end, turn.start_time, turn.end_time)
        if shared > best:
            best_label, best = turn.speaker_label, shared
    return best_label


def split_at_speaker_changes(
    segment: TranscriptSegment, turns: list[SpeakerSegment], fallback: str
) -> list[tuple[str, TranscriptSegment]]:
    """``(speaker, segment)`` pieces of *segment*, cut where the speaker changes between two words.

    Without word times there is nothing to cut at: the segment stays whole, on its main speaker.
    """
    label = speaker_of(segment.start_time, segment.end_time, turns, fallback)
    if not segment.words:
        return [(label, segment)]
    groups: list[tuple[str, list[dict]]] = []
    for word in segment.words:
        owner = speaker_of(word["start"], word["end"], turns, groups[-1][0] if groups else label)
        if groups and groups[-1][0] == owner:
            groups[-1][1].append(word)
        else:
            groups.append((owner, [word]))
    if len(groups) == 1:
        return [(groups[0][0], segment)]
    return [(owner, _from_words(segment, words)) for owner, words in groups]


def _from_words(segment: TranscriptSegment, words: list[dict]) -> TranscriptSegment:
    text = " ".join(word["word"].strip() for word in words)
    return replace(segment, text=text, start_time=words[0]["start"], end_time=words[-1]["end"], words=words)


def _read_frames(wav_path: str, start: float, end: float) -> tuple[object, bytes]:
    with wave.open(wav_path, "rb") as source:
        params = source.getparams()
        first = min(int(start * params.framerate), params.nframes)
        source.setpos(first)
        frames = source.readframes(max(0, int(end * params.framerate) - first))
    return params, frames


@contextlib.contextmanager
def turn_slice(wav_path: str, start: float, end: float) -> Iterator[tuple[str, float]]:
    """``(path, peak_rms)`` of the audio between *start* and *end*, as a temporary WAV removed on exit."""
    params, frames = _read_frames(wav_path, start, end)
    samples = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    rms = peak_window_rms(samples, params.framerate)
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as handle:
        path = handle.name
    try:
        with wave.open(path, "wb") as out:
            out.setparams(params)
            out.writeframes(frames)
        yield path, rms
    finally:
        Path(path).unlink(missing_ok=True)
