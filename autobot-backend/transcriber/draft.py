# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The transcript a run builds in memory: whether speakers were separated (#23661), the whole-file path
(#23662), and the one place it is written to the store.

The whole-file path is kept beside the per-turn one so the two can be measured against each other, and is
used for providers that separate speakers themselves.
"""

import asyncio
from dataclasses import dataclass, field

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from media.audio.diarization_loader import (
    REASON_ERROR,
    REASON_INTEGRITY,
    REASON_LIBRARY_MISSING,
    SeparationError,
)
from media.audio.pipeline import _wav_seconds, inference_budget_seconds
from transcriber.database import Database
from transcriber.turns import is_overlapping, overlap_regions, split_at_speaker_changes
from voice_processing.providers import TranscriptSegment

logger = get_logger(__name__)

SEPARATION_RAN = "ran"
SEPARATION_UNAVAILABLE = "unavailable"
SEPARATION_FAILED = "failed"
SEPARATION_BY_PROVIDER = "provider"

_FAILURE_REASONS = frozenset({REASON_ERROR, REASON_INTEGRITY})

#: A run that left more than this share of the speech time unrecognised does not replace an earlier transcript.
MOST_UNRECOGNISED_SHARE = 0.5


@dataclass(frozen=True)
class SeparationResult:
    """The outcome stored on the recording, and the speaker turns when separation ran; no status: not asked."""

    status: str | None
    turns: list = field(default_factory=list)
    reason: str | None = None
    #: The turns with no two speakers at once, for cutting audio; empty when the separator gives none.
    exclusive_turns: list = field(default_factory=list)
    #: Windows and settings the local separation used (#23944); None when it did not run here.
    method: dict | None = None


def library_missing() -> SeparationResult:
    logger.warning("Speaker separation unavailable: pyannote is not installed")
    return SeparationResult(SEPARATION_UNAVAILABLE, reason=REASON_LIBRARY_MISSING)


_separation_left_behind = False


def separation_left_behind() -> bool:
    """True once a separation ran past its budget here: its thread cannot be stopped and keeps the device busy."""
    return _separation_left_behind


async def run_separation(service, wav_path: str, expected_speakers: int | None = None) -> SeparationResult:
    """Separate *wav_path* into speaker turns. Never raises: a failure is part of the result.

    The only limit is a time budget that grows with the audio, so a separator that never returns ends as a
    failed one instead of holding the recording for good. The text is then made without speakers, as after any
    other failure: a host too slow to separate still gets a complete transcript, marked as not separated.
    """
    global _separation_left_behind  # noqa: PLW0603
    budget = inference_budget_seconds(await asyncio.to_thread(_wav_seconds, wav_path))
    work = service.diarize(wav_path, min_speakers=expected_speakers, max_speakers=expected_speakers)
    try:
        turns = await asyncio.wait_for(work, budget)
    except SeparationError as exc:
        logger.warning("Speaker separation did not run (%s): %s", exc.reason, exc)
        status = SEPARATION_FAILED if exc.reason in _FAILURE_REASONS else SEPARATION_UNAVAILABLE
        return SeparationResult(status, reason=exc.reason)
    except asyncio.TimeoutError:
        _separation_left_behind = True
        logger.error("Speaker separation ran past its budget of %.0f s; its thread is left behind", budget)
        return SeparationResult(SEPARATION_FAILED, reason=REASON_ERROR)
    except Exception as exc:
        logger.warning("Speaker separation failed: %s", type(exc).__name__)
        return SeparationResult(SEPARATION_FAILED, reason=REASON_ERROR)
    logger.info("Speaker separation: %d turns", len(turns))
    exclusive = getattr(turns, "exclusive", None) or []
    method = getattr(turns, "method", None)
    return SeparationResult(SEPARATION_RAN, turns=turns, exclusive_turns=exclusive, method=method)


SINGLE_SPEAKER_LABEL = "SPEAKER_00"


@dataclass
class DraftSegment:
    label: str
    start_time: float
    end_time: float
    text: str
    words: list[dict] | None = None
    is_overlap: bool = False


@dataclass
class Draft:
    """One run's result. Nothing is stored until it is complete."""

    segments: list[DraftSegment]
    separation: SeparationResult
    speaker_languages: dict[str, str | None] = field(default_factory=dict)
    engine: str | None = None
    failed_turns: int = 0
    noise_turns: int = 0
    #: ``[start, end, code]`` of the turns that were not recognised.
    unrecognised: list[list] = field(default_factory=list)
    #: The one language this run's turns were judged to be in; None: the run's language stands.
    language: str | None = None
    #: Seconds of the stretches that gave text, when the run went turn by turn.
    recognised_seconds: float = 0.0
    #: Why the ``unrecognised`` turns were not.
    reasons: list[str] = field(default_factory=list)

    def mostly_unrecognised(self) -> bool:
        missed = sum(end - start for start, end, _code in self.unrecognised)
        return missed > MOST_UNRECOGNISED_SHARE * (missed + self.recognised_seconds)

    def labels(self) -> list[str]:
        """Every speaker the run knows of: those with text, and those separation heard."""
        heard = {s.label for s in self.segments} | {t.speaker_label for t in self.separation.turns}
        return sorted(heard) or [SINGLE_SPEAKER_LABEL]


async def store_draft(db: Database, recording_id: int, draft: Draft, language: str | None) -> tuple[int, int]:
    """Write speakers and segments as a new, not yet visible version; return ``(version, speaker count)``."""
    version = await db.next_version(recording_id)
    if draft.separation.method is not None:
        await db.record_separation_method(recording_id, version, draft.separation.method)
    speaker_ids: dict[str, int] = {}
    for label in draft.labels():
        spoken = draft.speaker_languages.get(label) or language
        speaker_ids[label] = await db.create_speaker(
            recording_id, label=label, display_name=label, language=spoken, version=version
        )
    for seg in draft.segments:
        await db.create_segment(
            recording_id,
            speaker_id=speaker_ids[seg.label],
            start_time=seg.start_time,
            end_time=seg.end_time,
            text=seg.text,
            is_overlap=seg.is_overlap,
            words=seg.words,
            version=version,
        )
    return version, len(speaker_ids)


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
