# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Speaker turns: join neighbours, find overlap, split a whole-file segment at speaker changes (#23662)."""

from dataclasses import replace

from media.audio.diarization_service import SpeakerSegment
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
