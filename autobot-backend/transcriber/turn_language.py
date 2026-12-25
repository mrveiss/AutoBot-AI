# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which language each speaker turn is in (#23663).

A long turn decides its own language from the audio. A short one never does: it takes its speaker's
language from that speaker's longer turns, else the recording's. A doubtful long turn is tried in the
likeliest languages on this host and the better-scoring one is kept; that turn is not sent to another party
(a provider that names speakers has had the whole file before any turn is judged). Neither is a long turn
the model could not judge at all: the language it inherits is a hint for this host, not a decision.
No decoder prompt is used anywhere, so no prompt text can be transcribed as speech.
"""

import asyncio
import time
from collections import defaultdict
from dataclasses import dataclass

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from media.audio.pipeline import (
    LanguageGuess,
    get_whisper_pipeline,
    language_ranking_path,
    run_inference,
    transcription_score,
)
from media.audio.recorded_model import recorded_pipeline
from media.audio.wav_slices import turn_slice
from voice_processing.providers import TranscriptionUnavailableError

logger = get_logger(__name__)


@dataclass(frozen=True)
class TurnLanguage:
    code: str | None
    decided: bool  # False: nothing decided it, so the turn stays on this host


class WhisperEar:
    """Language ranking and transcription scores from the local model. Both calls BLOCK."""

    def rank(self, path: str) -> list[LanguageGuess]:
        pipe = recorded_pipeline(get_whisper_pipeline)[0]
        return [] if pipe is None else language_ranking_path(pipe, path)

    def score(self, path: str, code: str) -> float | None:
        pipe = recorded_pipeline(get_whisper_pipeline)[0]
        return None if pipe is None else transcription_score(pipe, path, code)


def configured_languages() -> set[str]:
    raw = env("AUTOBOT_TRANSCRIBER_TURN_LANGUAGES")
    return {code.strip().lower() for code in raw.split(",") if code.strip()}


def _is_short(turn) -> bool:
    return turn.end_time - turn.start_time < env("AUTOBOT_TRANSCRIBER_SHORT_TURN_SECONDS")


def _hear_turn(ear, wav_path: str, turn) -> TurnLanguage | None:
    """What the turn's own audio says; ``None`` when the model cannot tell anything at all. BLOCKING."""
    allowed = configured_languages()
    with turn_slice(wav_path, turn.start_time, turn.end_time) as (path, _rms):
        guesses = [g for g in ear.rank(path) if not allowed or g.code in allowed]
        if not guesses:
            return None
        if guesses[0].confidence >= env("AUTOBOT_TRANSCRIBER_LANGUAGE_ID_MIN_CONFIDENCE"):
            return TurnLanguage(guesses[0].code, True)
        tries = guesses[: env("AUTOBOT_TRANSCRIBER_TURN_LANGUAGE_TRIES")]
        scored = [(ear.score(path, g.code), g.code) for g in tries]
    measured = [(score, code) for score, code in scored if score is not None]
    best = max(measured)[1] if measured else guesses[0].code
    return TurnLanguage(best, False)


def speaker_majorities(turns: list, heard: dict[int, TurnLanguage], decided: bool = True) -> dict[str, str]:
    """Each speaker's language by speaking time, over their own decided (or doubtful) turns."""
    seconds: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for index, language in heard.items():
        if language.decided is decided and language.code:
            turn = turns[index]
            seconds[turn.speaker_label][language.code] += turn.end_time - turn.start_time
    return {label: max(totals, key=totals.get) for label, totals in seconds.items()}


def plan_languages(ear, wav_path: str, turns: list, recording_language: str | None) -> tuple[list, dict]:
    """``(language per turn, language per speaker)``. BLOCKING."""
    started = time.monotonic()
    heard, unheard = {}, {}
    for index, turn in enumerate(turns):
        if not _is_short(turn):
            language = _hear_turn(ear, wav_path, turn)
            if language is None:
                unheard[index] = turn.speaker_label
            else:
                heard[index] = language
    sure = speaker_majorities(turns, heard)
    doubtful = speaker_majorities(turns, heard, decided=False)
    speakers, in_doubt = {**doubtful, **sure}, {*doubtful, *unheard.values()}
    plan = []
    for index, turn in enumerate(turns):
        label = turn.speaker_label
        inherited = speakers.get(label) or recording_language
        is_decided = inherited is not None and index not in unheard and (label in sure or label not in in_doubt)
        plan.append(heard.get(index) or TurnLanguage(inherited, is_decided))
    logger.info("Turn languages: %d turns planned in %.1fs", len(turns), time.monotonic() - started)
    return plan, speakers


async def transcribe_turn_in(registry, path: str, code: str, session):
    """Transcribe in *code*. When only the chosen provider covers it and that one fails, this host takes the turn."""
    chain = await asyncio.to_thread(registry.get_all_providers, code)
    if not chain:
        return await registry.transcribe_local(path, code)
    try:
        return await registry.transcribe_with_fallback(path, code, session)
    except TranscriptionUnavailableError as exc:
        if any(not provider.is_external for provider in chain):
            raise  # an engine on this host has tried the turn already
        reasons = exc.reasons
    try:
        return await registry.transcribe_local(path, code)
    except TranscriptionUnavailableError as exc:
        raise TranscriptionUnavailableError(code, [*reasons, *exc.reasons]) from exc


class TurnLanguageRoute:
    """Transcribe each turn in its planned language, holding the external-provider rules."""

    def __init__(self, wav_path: str, recording_route: str, recording_language: str | None, ear=None) -> None:
        self._wav_path = wav_path
        self.recording_route = recording_route
        self._recording_language = recording_language
        self._ear = ear or WhisperEar()
        self._plan: dict[tuple[float, float], TurnLanguage] = {}
        self._speakers: dict[str, str] = {}

    async def prepare(self, turns: list) -> None:
        plan, self._speakers = await run_inference(
            plan_languages, self._ear, self._wav_path, turns, self._recording_language
        )
        self._plan = {(t.start_time, t.end_time): language for t, language in zip(turns, plan)}

    async def transcribe(self, registry, path: str, turn, session):
        language = self._plan[(turn.start_time, turn.end_time)]
        if not language.decided:
            return await registry.transcribe_local(path, language.code or self.recording_route)
        return await transcribe_turn_in(registry, path, language.code, session)

    def language_of(self, turn) -> str | None:
        return self._plan[(turn.start_time, turn.end_time)].code

    def speaker_languages(self) -> dict[str, str]:
        return self._speakers
