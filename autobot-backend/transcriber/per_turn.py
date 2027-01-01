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
from media.audio.recording_energy import measure_wav_levels
from transcriber.draft import SINGLE_SPEAKER_LABEL, Draft, DraftSegment, SeparationResult
from transcriber.turn_language import NO_SPEECH_DETECTED, transcribe_turn_in
from transcriber.turns import cut_turn, is_overlapping, join_turns, overlap_regions, work_slice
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

    def longest_piece(self) -> float:
        return env("AUTOBOT_TRANSCRIBER_TURN_MAX_SECONDS")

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
    #: Seconds of the stretches that gave text.
    heard_seconds: float = 0.0

    def drop_as_noise(self, turn, why: str) -> None:
        logger.info("Turn %.2f-%.2fs dropped as noise: %s", turn.start_time, turn.end_time, why)
        self.noise += 1


def _placed(piece: TranscriptSegment, turn) -> DraftSegment:
    """A turn-relative segment on the recording's clock; an untimed one takes the turn's bounds."""
    offset, length = turn.start_time, turn.end_time - turn.start_time
    start, end = min(piece.start_time, length), min(piece.end_time, length)
    if end <= start:  # no end: it ends with the stretch, and one that starts nowhere takes all of it
        start, end = (start if start < length else 0.0), length
    words = None
    if piece.words:
        words = [{**w, "start": w["start"] + offset, "end": w["end"] + offset} for w in piece.words]
    return DraftSegment(turn.speaker_label, offset + start, offset + end, piece.text, words)


def engine_hung_in(exc: TranscriptionUnavailableError) -> bool:
    return whisper_engine_hung() or any(r.endswith(f": {TranscriptionEngineHung.__name__}") for r in exc.reasons)


@asynccontextmanager
async def _slice_off_loop(wav_path: str, turn):
    """:func:`work_slice` of *turn*, cut and removed off the event loop."""
    piece = work_slice(wav_path, turn)
    entered = await asyncio.to_thread(piece.__enter__)
    try:
        yield entered
    finally:
        await asyncio.to_thread(piece.__exit__, None, None, None)


def _is_noise(text: str, language: str | None, rms: float) -> bool:
    """The recording's words never reach the log."""
    return hallucination_filter.is_silence_hallucination(text, language, rms=rms, log_text=False)


async def _hear_pieces(registry, wav_path: str, turn, route, session) -> tuple[list, list]:
    """``(heard, missed)`` of the stretches of *turn* with sound; to the reader it is one turn.

    *heard* is ``(outcome, stretch, peak_rms)``, *missed* ``(stretch, error)``: a piece that fails takes no other
    with it. A hung engine ends the run. After a provider has failed, *session* lets nothing more reach it.
    """
    heard, missed = [], []
    for piece in await asyncio.to_thread(cut_turn, wav_path, turn, route.longest_piece()):
        async with _slice_off_loop(wav_path, piece) as (path, peak):
            if peak < hallucination_filter.SILENCE_RMS_THRESHOLD:
                continue
            try:
                heard.append((await route.transcribe(registry, path, piece, session), piece, peak))
            except TranscriptionUnavailableError as exc:
                if engine_hung_in(exc):  # a run cut short is a failed run, also when the engine has since recovered
                    raise
                missed.append((piece, exc))
    return heard, missed


def _record_missed(tally: _Tally, missed: list[tuple]) -> None:
    """Note what of one turn was not recognised, and why; pieces that touch and failed alike are one stretch."""
    stretches: list[list] = []
    for stretch, exc in missed:
        logger.warning("Turn %.2f-%.2fs failed: %s", stretch.start_time, stretch.end_time, exc)
        tally.reasons.extend(exc.reasons)
        start, end = round(stretch.start_time, 2), round(stretch.end_time, 2)
        if stretches and stretches[-1][1:] == [start, exc.code]:
            stretches[-1][1] = end
        else:
            stretches.append([start, end, exc.code])
    tally.unrecognised.extend(stretches)


def _keep_speech(tally: _Tally, turn, route, heard: list[tuple], missing: bool) -> None:
    """Add the speech of one turn's *heard* pieces to *tally*; noise counts once for the turn.

    A turn that gave no speech has failed when part of it is *missing*, and is noise otherwise.
    """
    worded = [(s, outcome, piece, rms) for outcome, piece, rms in heard for s in outcome.segments if s.text.strip()]
    kept = [(s, o, piece) for s, o, piece, rms in worded if not _is_noise(s.text, route.language_of(piece), rms)]
    if not kept:
        if missing:
            tally.failed += 1
        else:
            tally.drop_as_noise(turn, "no speech recognised")
        return
    if len(kept) < len(worded):
        tally.drop_as_noise(turn, f"{len(worded) - len(kept)} piece(s) of it are known noise artifacts")
    tally.heard += 1
    tally.heard_seconds += sum(end - start for start, end in {(p.start_time, p.end_time) for _s, _o, p in kept})
    for segment, outcome, piece in kept:
        name = getattr(outcome.provider, "provider_name", None)
        if name and name not in tally.engines:
            tally.engines.append(name)
        tally.rows.append(_placed(segment, piece))


async def _transcribe_turn(registry, wav_path: str, turn, route, session: ExternalSession, tally: _Tally) -> None:
    """One turn: transcribed, dropped as noise with a reason, or counted as failed. Never silently lost.

    A long turn of which only a part failed keeps the rest and is not counted as failed.

    A hung engine ends the run instead: the earlier transcript stays the one shown.
    """
    energy = await asyncio.to_thread(measure_wav_levels, wav_path, turn.start_time, turn.end_time)
    if energy.peak_rms < hallucination_filter.SILENCE_RMS_THRESHOLD:
        tally.drop_as_noise(turn, f"peak audio RMS {energy.peak_rms:.5f} is below the silence floor")
        return
    heard, missed = await _hear_pieces(registry, wav_path, turn, route, session)
    _record_missed(tally, missed)
    _keep_speech(tally, turn, route, heard, bool(missed))


def readable_turns(separation: SeparationResult) -> list:
    return join_turns(
        separation.exclusive_turns or separation.turns,  # exclusive: overlapped words are heard once
        max_gap=env("AUTOBOT_TRANSCRIBER_TURN_JOIN_GAP_SECONDS"),
        max_seconds=env("AUTOBOT_TRANSCRIBER_TURN_MAX_SECONDS"),
    )


def with_stretches(wav_path: str, separation: SeparationResult) -> SeparationResult:
    """*separation*, with stretches of the audio cut at quiet points as its turns when it has none (#23663). BLOCKING.

    What the languages of a recording are judged on, and what is transcribed one by one when it holds several.
    """
    if separation.turns:
        return separation
    total = wav_seconds(wav_path)
    if total is None:  # no stretches would read as a recording with nothing in it
        raise ValueError(f"Cannot read the length of the extracted audio: {wav_path}")
    whole = SpeakerSegment(SINGLE_SPEAKER_LABEL, 0.0, total)
    turns = cut_turn(wav_path, whole, env("AUTOBOT_TRANSCRIBER_TURN_MAX_SECONDS")) if total > 0 else []
    return replace(separation, turns=turns)


def _failed_codes(unrecognised: list) -> set[str]:
    """Why turns failed. One without detected speech that was not sent is listed, but fails no run (#22302)."""
    return {code for _start, _end, code in unrecognised if code != NO_SPEECH_DETECTED}


def unrecognised_error(language: str, reasons: list, unrecognised: list) -> TranscriptionUnavailableError:
    """Why a run failed whose turns were not recognised; *unrecognised* is kept in its failure reason."""
    codes = _failed_codes(unrecognised) or {code for _start, _end, code in unrecognised}
    code = codes.pop() if len(codes) == 1 else ENGINE_FAILED
    error = TranscriptionUnavailableError(language, sorted(set(reasons)), code=code)
    error.unrecognised = unrecognised
    return error


def _mark_overlaps(rows: list[DraftSegment], separation: SeparationResult) -> None:
    regions = overlap_regions(separation.turns)
    min_overlap = env("AUTOBOT_TRANSCRIBER_OVERLAP_MIN_SECONDS")
    for row in rows:
        row.is_overlap = is_overlapping(row.start_time, row.end_time, regions, min_overlap)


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
    if _failed_codes(tally.unrecognised) and not tally.heard:
        raise unrecognised_error(route.recording_route, tally.reasons, tally.unrecognised)
    _mark_overlaps(tally.rows, separation)
    return Draft(
        sorted(tally.rows, key=lambda r: (r.start_time, r.end_time)),
        separation,
        speaker_languages=route.speaker_languages(),
        engine=", ".join(tally.engines) or None,
        failed_turns=tally.failed,
        noise_turns=tally.noise,
        unrecognised=tally.unrecognised,
        recognised_seconds=tally.heard_seconds,
        reasons=tally.reasons,
    )
