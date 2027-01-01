# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Speaker turns: join neighbours, cut long ones, find overlap, split a segment at speaker changes (#23662)."""

import os
from dataclasses import replace

from media.audio.chunked_transcription import plan_pieces
from media.audio.diarization_service import SpeakerSegment
from media.audio.recording_energy import measure_wav_levels
from media.audio.wav_slices import turn_slice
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


def cut_turn(wav_path: str, turn: SpeakerSegment, longest: float) -> list[SpeakerSegment]:
    """*turn* as stretches of at most about *longest* seconds, cut at quiet points. BLOCKING.

    The stretches touch and never overlap, so no audio is heard twice or left out; a short tail joins the one before.
    """
    if turn.end_time - turn.start_time <= longest:
        return [turn]
    energy = measure_wav_levels(wav_path, turn.start_time, turn.end_time)
    step, start = energy.window_seconds, turn.start_time
    return [
        SpeakerSegment(turn.speaker_label, start + first * step, min(start + last * step, turn.end_time))
        for first, last in plan_pieces(energy, longest)
    ]


def work_slice(wav_path: str, turn: SpeakerSegment):
    """:func:`turn_slice` of *turn*, kept beside *wav_path*: the run's own work folder (#23731)."""
    return turn_slice(wav_path, turn.start_time, turn.end_time, os.path.dirname(os.path.abspath(wav_path)))


def _shared_seconds(start: float, end: float, other_start: float, other_end: float) -> float:
    return max(0.0, min(end, other_end) - max(start, other_start))


def overlap_regions(turns: list[SpeakerSegment]) -> list[tuple[float, float]]:
    """The stretches where two or more different speakers talk at once, each stretch once."""
    ordered = sorted(turns, key=lambda t: t.start_time)
    regions: list[tuple[float, float]] = []
    for index, turn in enumerate(ordered):
        for other in ordered[index + 1 :]:
            if other.start_time >= turn.end_time:
                break
            if other.speaker_label != turn.speaker_label:
                regions.append((other.start_time, min(turn.end_time, other.end_time)))
    merged: list[tuple[float, float]] = []
    for start, end in sorted(regions):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def is_overlapping(start: float, end: float, regions: list[tuple[float, float]], min_seconds: float) -> bool:
    shared = sum(_shared_seconds(start, end, a, b) for a, b in regions)
    return shared > 0 and shared >= min_seconds  # a minimum of zero still needs some overlap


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
    texts = _texts_of(segment.text, [words for _, words in groups])
    return [
        (owner, replace(segment, text=text, start_time=words[0]["start"], end_time=words[-1]["end"], words=words))
        for (owner, words), text in zip(groups, texts)
    ]


def _texts_of(text: str, groups: list[list[dict]]) -> list[str]:
    """What *text* says for each group of its words, spaced as the engine spaced it: some scripts use no spaces.

    Joined with spaces when the words are not all in the text in their order.
    """
    cuts, at = [], 0
    for words in groups:
        for index, word in enumerate(words):
            found = text.find(word["word"].strip(), at)
            if found < 0:
                return [" ".join(w["word"].strip() for w in group) for group in groups]
            if index == 0:
                cuts.append(found)
            at = found + len(word["word"].strip())
    cuts[0] = 0
    return [text[start:end].strip() for start, end in zip(cuts, [*cuts[1:], len(text)])]
