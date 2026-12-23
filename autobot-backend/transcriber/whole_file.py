# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The whole-file path: transcribe once, then give the text to speakers (#23662).

Kept beside the per-turn path so the two can be measured against each other, and used for providers that
separate speakers themselves.
"""

from autobot_shared.env_registry import env
from transcriber.draft import SINGLE_SPEAKER_LABEL, Draft, DraftSegment
from transcriber.separation import SEPARATION_BY_PROVIDER, SeparationResult
from transcriber.turns import is_overlapping, overlap_regions, split_at_speaker_changes
from voice_processing.providers import TranscriptSegment


def provider_diarizes(provider: object | None, segments: list[TranscriptSegment]) -> bool:
    """True if the provider declares it diarizes AND produced speaker-labeled segments (#17778)."""
    if provider is None or not getattr(provider, "diarizes", False):
        return False
    return any(s.speaker for s in segments)


def draft_from_provider(provider: object, segments: list[TranscriptSegment]) -> Draft:
    """The provider already named the speakers: take its segments as they are."""
    rows = [
        DraftSegment(s.speaker or SINGLE_SPEAKER_LABEL, s.start_time, s.end_time, s.text, s.words) for s in segments
    ]
    return Draft(rows, SeparationResult(SEPARATION_BY_PROVIDER), engine=getattr(provider, "provider_name", None))


def draft_from_whole_file(
    provider: object | None, segments: list[TranscriptSegment], separation: SeparationResult
) -> Draft:
    """Assign whole-file segments to the separated speakers, cutting at speaker changes where words allow."""
    regions = overlap_regions(separation.turns)
    min_overlap = env("AUTOBOT_TRANSCRIBER_OVERLAP_MIN_SECONDS")
    rows = []
    for segment in segments:
        for label, piece in split_at_speaker_changes(segment, separation.turns, SINGLE_SPEAKER_LABEL):
            overlap = is_overlapping(piece.start_time, piece.end_time, regions, min_overlap)
            rows.append(DraftSegment(label, piece.start_time, piece.end_time, piece.text, piece.words, overlap))
    return Draft(rows, separation, engine=getattr(provider, "provider_name", None))
