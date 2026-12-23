# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The transcript a run builds in memory, and the one place it is written to the store (#23662)."""

from dataclasses import dataclass, field

from transcriber.database import Database
from transcriber.separation import SeparationResult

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

    def labels(self) -> list[str]:
        """Every speaker the run knows of: those with text, and those separation heard."""
        heard = {s.label for s in self.segments} | {t.speaker_label for t in self.separation.turns}
        return sorted(heard) or [SINGLE_SPEAKER_LABEL]


async def store_draft(db: Database, recording_id: int, draft: Draft, language: str | None) -> tuple[int, int]:
    """Write speakers and segments as a new, not yet visible version; return ``(version, speaker count)``."""
    version = await db.next_version(recording_id)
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
