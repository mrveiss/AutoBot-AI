# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The per-turn path: separate first, then transcribe each speaker turn (#23662)."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from media.audio.diarization_service import SpeakerSegment
from media.audio.input_length import wav_seconds
from media.audio.pipeline import TranscriptionEngineHung, whisper_engine_hung
from media.audio.wav_slices import turn_slice
from transcriber.draft import SINGLE_SPEAKER_LABEL, Draft, DraftSegment, SeparationResult
from transcriber.turn_language import NO_SPEECH_DETECTED, transcribe_turn_in
from transcriber.turns import is_overlapping, join_turns, overlap_regions
from voice_processing import hallucination_filter
from voice_processing.providers import (
    ENGINE_FAILED,
    ExternalSession,
    TranscriptionUnavailableError,
    TranscriptSegment,
)

logger = get_logger(__name__)


class RecordingRoute:
    """Every turn follows one language: the one the user named for this run (#23663)."""

    def __init__(self, routing: str, language: str | None) -> None:
        self.recording_route = routing
        self._language = language

    async def prepare(self, turns: list) -> None:
        return None

    async def transcribe(self, registry, path: str, turn, session):
        return await transcribe_turn_in(registry, path, self.recording_route, session)

    def language_of(self, turn) -> str | None:
        return self._language

    def speaker_languages(self) -> dict[str, str | None]:
        return {}


@dataclass
class _Tally:
    """What the turns so far produced."""

    rows: list[DraftSegment] = field(default_factory=list)
    engines: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    #: ``[start, end, code]`` of each turn that was not recognised (#24187).
    unrecognised: list[list] = field(default_factory=list)
    failed: int = 0
    noise: int = 0
    heard: int = 0

    def drop_as_noise(self, turn, why: str) -> None:
        logger.info("Turn %.2f-%.2fs dropped as noise: %s", turn.start_time, turn.end_time, why)
        self.noise += 1


def _placed(piece: TranscriptSegment, turn) -> DraftSegment:
    """A turn-relative segment on the recording's clock; an untimed one takes the turn's bounds."""
    offset, length = turn.start_time, turn.end_time - turn.start_time
    start, end = min(piece.start_time, length), min(piece.end_time, length)
    if end <= start:
        start, end = 0.0, length
    words = None
    if piece.words:
        words = [{**w, "start": w["start"] + offset, "end": w["end"] + offset} for w in piece.words]
    return DraftSegment(turn.speaker_label, offset + start, offset + end, piece.text, words)


def engine_hung_in(exc: TranscriptionUnavailableError) -> bool:
    return whisper_engine_hung() or any(r.endswith(f": {TranscriptionEngineHung.__name__}") for r in exc.reasons)


@asynccontextmanager
async def _slice_off_loop(wav_path: str, turn):
    """:func:`turn_slice` of *turn*, cut and removed off the event loop."""
    piece = turn_slice(wav_path, turn.start_time, turn.end_time)
    entered = await asyncio.to_thread(piece.__enter__)
    try:
        yield entered
    finally:
        await asyncio.to_thread(piece.__exit__, None, None, None)


def _is_noise(text: str, language: str | None, rms: float) -> bool:
    """The recording's words never reach the log."""
    return hallucination_filter.is_silence_hallucination(text, language, rms=rms, log_text=False)


async def _transcribe_turn(registry, wav_path: str, turn, route, session: ExternalSession, tally: _Tally) -> None:
    """One turn: transcribed, dropped as noise with a reason, or counted as failed. Never silently lost.

    A hung engine ends the run instead: the earlier transcript stays the one shown.
    """
    async with _slice_off_loop(wav_path, turn) as (path, rms):
        if rms < hallucination_filter.SILENCE_RMS_THRESHOLD:
            tally.drop_as_noise(turn, f"peak audio RMS {rms:.5f} is below the silence floor")
            return
        try:
            outcome = await route.transcribe(registry, path, turn, session)
        except TranscriptionUnavailableError as exc:
            if engine_hung_in(exc):  # a run cut short is a failed run, also when the engine has since recovered
                raise
            logger.warning("Turn %.2f-%.2fs failed: %s", turn.start_time, turn.end_time, exc)
            tally.failed += 1
            tally.reasons.extend(exc.reasons)
            tally.unrecognised.append([round(turn.start_time, 2), round(turn.end_time, 2), exc.code])
            return
    language = route.language_of(turn)
    worded = [s for s in outcome.segments if s.text.strip()]
    kept = [s for s in worded if not _is_noise(s.text, language, rms)]
    if not kept:
        tally.drop_as_noise(turn, "no speech recognised")
        return
    if len(kept) < len(worded):
        tally.drop_as_noise(turn, f"{len(worded) - len(kept)} piece(s) of it are known noise artifacts")
    tally.heard += 1
    name = getattr(outcome.provider, "provider_name", None)
    if name and name not in tally.engines:
        tally.engines.append(name)
    tally.rows.extend(_placed(s, turn) for s in kept)


def readable_turns(separation: SeparationResult) -> list:
    return join_turns(
        separation.exclusive_turns or separation.turns,  # exclusive: overlapped words are heard once
        max_gap=env("AUTOBOT_TRANSCRIBER_TURN_JOIN_GAP_SECONDS"),
        max_seconds=env("AUTOBOT_TRANSCRIBER_TURN_MAX_SECONDS"),
    )


def with_stretches(wav_path: str, separation: SeparationResult) -> SeparationResult:
    """*separation*, with equal stretches of the audio as its turns when it has none (#23663). BLOCKING.

    What the languages of a recording are judged on, and what is transcribed one by one when it holds several.
    """
    if separation.turns:
        return separation
    total, step = wav_seconds(wav_path), env("AUTOBOT_TRANSCRIBER_TURN_MAX_SECONDS")
    if total is None:  # no stretches would read as a recording with nothing in it
        raise ValueError(f"Cannot read the length of the extracted audio: {wav_path}")
    starts = [index * step for index in range(int(total // step) + 1) if index * step < total]
    turns = [SpeakerSegment(SINGLE_SPEAKER_LABEL, start, min(start + step, total)) for start in starts]
    return replace(separation, turns=turns)


async def draft_per_turn(
    registry, wav_path: str, separation: SeparationResult, route, session: ExternalSession | None = None
) -> Draft:
    """Transcribe every turn of *separation* using the language *route* gives it.

    *session* carries the external provider this recording has already reached, if any.
    """
    turns = await asyncio.to_thread(readable_turns, separation)
    await route.prepare(turns)
    session, tally = session or ExternalSession(), _Tally()
    session.by_turn = True  # from here a failure ends that provider's part in this recording
    for turn in turns:
        await _transcribe_turn(registry, wav_path, turn, route, session, tally)
    # turns without detected speech that were not sent do not fail a run; any other failure does
    codes = {code for _start, _end, code in tally.unrecognised if code != NO_SPEECH_DETECTED}
    if codes and not tally.heard:
        code = codes.pop() if len(codes) == 1 else ENGINE_FAILED
        error = TranscriptionUnavailableError(route.recording_route, sorted(set(tally.reasons)), code=code)
        error.unrecognised = tally.unrecognised  # kept in the run's failure reason
        raise error
    regions = overlap_regions(separation.turns)
    min_overlap = env("AUTOBOT_TRANSCRIBER_OVERLAP_MIN_SECONDS")
    for row in tally.rows:
        row.is_overlap = is_overlapping(row.start_time, row.end_time, regions, min_overlap)
    rows = sorted(tally.rows, key=lambda r: (r.start_time, r.end_time))
    return Draft(
        rows,
        separation,
        speaker_languages=route.speaker_languages(),
        engine=", ".join(tally.engines) or None,
        failed_turns=tally.failed,
        noise_turns=tally.noise,
        unrecognised=tally.unrecognised,
    )
