# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Run speaker separation and say what happened, so "one speaker" never hides "it did not run" (#23661)."""

from dataclasses import dataclass, field

from autobot_shared.logging_manager import get_logger
from media.audio.diarization_loader import (
    REASON_ERROR,
    REASON_INTEGRITY,
    REASON_LIBRARY_MISSING,
    SeparationError,
)

logger = get_logger(__name__)

SEPARATION_RAN = "ran"
SEPARATION_UNAVAILABLE = "unavailable"
SEPARATION_FAILED = "failed"
SEPARATION_BY_PROVIDER = "provider"

_FAILURE_REASONS = frozenset({REASON_ERROR, REASON_INTEGRITY})


@dataclass(frozen=True)
class SeparationResult:
    """The outcome stored on the recording, and the speaker turns when separation ran."""

    status: str
    turns: list = field(default_factory=list)
    reason: str | None = None


def library_missing() -> SeparationResult:
    logger.warning("Speaker separation unavailable: pyannote is not installed")
    return SeparationResult(SEPARATION_UNAVAILABLE, reason=REASON_LIBRARY_MISSING)


async def run_separation(service, wav_path: str, expected_speakers: int | None = None) -> SeparationResult:
    """Separate *wav_path* into speaker turns. Never raises: a failure is part of the result."""
    try:
        turns = await service.diarize(wav_path, min_speakers=expected_speakers, max_speakers=expected_speakers)
    except SeparationError as exc:
        logger.warning("Speaker separation did not run (%s): %s", exc.reason, exc)
        status = SEPARATION_FAILED if exc.reason in _FAILURE_REASONS else SEPARATION_UNAVAILABLE
        return SeparationResult(status, reason=exc.reason)
    except Exception as exc:
        logger.warning("Speaker separation failed: %s", type(exc).__name__)
        return SeparationResult(SEPARATION_FAILED, reason=REASON_ERROR)
    logger.info("Speaker separation: %d turns", len(turns))
    return SeparationResult(SEPARATION_RAN, turns=turns)
