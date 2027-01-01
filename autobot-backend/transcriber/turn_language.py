# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which language each speaker turn is in (#23663).

A turn longer than the model's window is judged piece by piece, and each piece counts as a turn of its own here,
so a turn whose language changes is never one decided language.
A long turn decides its own language from the audio. A short one never does: it takes its speaker's
language from that speaker's longer turns, else the recording's. A doubtful long turn is tried in the
likeliest languages and the better-scoring one is kept; that turn is not sent to another party. Neither is a long turn
the model could not judge at all: the language it inherits is a hint for this host, not a decision. While an
external provider is chosen such a turn is not recognised: it may not be sent, and this server does not take over.
A silent turn decides no language and puts none in doubt.
Neither does a long turn in which the speech detector hears no speech. It is never dropped for that, as the detector
can miss quiet or sung speech: this server transcribes it, and while an external provider is chosen it is not sent
but listed as not recognised. With an external provider chosen, a whole recording goes
to it only when every turn with sound is of one decided language (:meth:`TurnLanguageRoute.only_language`).
No decoder prompt is used anywhere, so no prompt text can be transcribed as speech.
"""

import asyncio
import time
from collections import defaultdict
from dataclasses import dataclass

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from media.audio.pipeline import (
    NOTHING_HEARD,
    SHORT_FORM_SECONDS,
    LanguageGuess,
    get_whisper_pipeline,
    language_ranking_path,
    run_inference,
    transcription_score,
)
from media.audio.recorded_model import recorded_pipeline
from media.audio.recording_energy import measure_wav_levels
from transcriber.turns import cut_turn, work_slice
from voice_processing.hallucination_filter import SILENCE_RMS_THRESHOLD
from voice_processing.providers import TranscriptionUnavailableError

logger = get_logger(__name__)

#: Why a turn without detected speech is listed as not recognised while an external provider is chosen (#22302).
NO_SPEECH_DETECTED = "no_speech_detected"


@dataclass(frozen=True)
class TurnLanguage:
    code: str | None
    decided: bool  # False: nothing decided it, so the turn is never sent to a provider
    silent: bool = False  # no sound: the turn is dropped as noise, and says nothing about languages
    speechless: bool = False  # sound in which no speech was detected: kept, and says nothing about languages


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
    with work_slice(wav_path, turn) as (path, _rms):
        ranked = ear.rank(path)
        if ranked == [NOTHING_HEARD]:  # a stretch is the checked window, or that and a short tail (longest_judged)
            return TurnLanguage(None, False, speechless=True)
        guesses = [g for g in ranked if not allowed or g.code in allowed]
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


def _is_silent(wav_path: str, turn) -> bool:
    return measure_wav_levels(wav_path, turn.start_time, turn.end_time).peak_rms < SILENCE_RMS_THRESHOLD


def _hear_long_turns(ear, wav_path: str, turns: list, silent: set[int]) -> tuple[dict, dict, set]:
    """``(language per turn heard, speaker per turn nobody could judge, turns without speech)``. BLOCKING."""
    heard, unheard, speechless = {}, {}, set()
    for index, turn in enumerate(turns):
        if index in silent or _is_short(turn):
            continue
        language = _hear_turn(ear, wav_path, turn)
        if language is None:
            unheard[index] = turn.speaker_label
        elif language.speechless:
            speechless.add(index)
        else:
            heard[index] = language
    return heard, unheard, speechless


def plan_languages(ear, wav_path: str, turns: list, recording_language: str | None) -> tuple[list, dict]:
    """``(language per turn, language per speaker)``. BLOCKING."""
    started = time.monotonic()
    silent = {index for index, turn in enumerate(turns) if _is_silent(wav_path, turn)}
    heard, unheard, speechless = _hear_long_turns(ear, wav_path, turns, silent)
    sure = speaker_majorities(turns, heard)
    doubtful = speaker_majorities(turns, heard, decided=False)
    speakers, in_doubt = {**doubtful, **sure}, {*doubtful, *unheard.values()}
    plan = []
    for index, turn in enumerate(turns):
        label = turn.speaker_label
        inherited = speakers.get(label) or recording_language
        is_decided = inherited is not None and index not in unheard and (label in sure or label not in in_doubt)
        if index in speechless:
            plan.append(TurnLanguage(inherited, False, speechless=True))
        else:
            plan.append(heard.get(index) or TurnLanguage(inherited, is_decided, silent=index in silent))
    logger.info("Turn languages: %d turns planned in %.1fs", len(turns), time.monotonic() - started)
    return plan, speakers


def longest_judged() -> float:
    """The longest stretch judged as one: never more than the model hears of it."""
    return min(env("AUTOBOT_TRANSCRIBER_TURN_MAX_SECONDS"), SHORT_FORM_SECONDS)


def _span(turn) -> tuple[float, float]:
    return turn.start_time, turn.end_time


def plan_piece_languages(ear, wav_path: str, turns: list, recording_language: str | None) -> tuple[dict, dict]:
    """``(language per stretch of *turns*, language per speaker)``; a long turn is several stretches. BLOCKING."""
    pieces = [piece for turn in turns for piece in cut_turn(wav_path, turn, longest_judged())]
    plan, speakers = plan_languages(ear, wav_path, pieces, recording_language)
    return {_span(piece): language for piece, language in zip(pieces, plan)}, speakers


async def transcribe_turn_in(registry, path: str, code: str, session):
    """Transcribe in *code* with what was chosen. What that cannot do is not recognised, never taken over (#24187)."""
    chain = await asyncio.to_thread(registry.get_all_providers, code)
    if not chain:  # no engine registered for it: this server's, or nothing while a provider is chosen
        return await registry.transcribe_local(path, code)
    return await registry.transcribe_with_fallback(path, code, session)


class TurnLanguageRoute:
    """Transcribe each turn in its planned language, holding the external-provider rules."""

    def __init__(self, wav_path: str, recording_route: str, recording_language: str | None, ear=None) -> None:
        self._wav_path = wav_path
        self.recording_route = recording_route
        self._recording_language = recording_language
        self._ear = ear or WhisperEar()
        self._plan: dict[tuple[float, float], TurnLanguage] = {}
        self._speakers: dict[str, str] = {}
        self._judged: set[tuple[float, float]] = set()

    def longest_piece(self) -> float:
        return longest_judged()

    async def prepare(self, turns: list) -> None:
        if all(_span(t) in self._judged for t in turns):
            return  # heard already, when the whole recording was judged
        self._plan, self._speakers = await run_inference(
            plan_piece_languages, self._ear, self._wav_path, turns, self._recording_language
        )
        self._judged = {_span(t) for t in turns}

    async def only_language(self, turns: list) -> str | None:
        """The one decided language of every turn with speech in *turns*; None when there is no such one."""
        await self.prepare(turns)
        spoken = [heard for heard in self._plan.values() if not (heard.silent or heard.speechless)]
        codes = {language.code for language in spoken}
        if len(codes) == 1 and all(language.decided for language in spoken):
            return codes.pop()
        return None

    async def transcribe(self, registry, path: str, turn, session):
        language = self._plan[_span(turn)]
        if language.speechless and await asyncio.to_thread(registry.external_provider_chosen):
            reason = "no speech was detected, so nothing is sent to a provider"
            raise TranscriptionUnavailableError(self.recording_route, [reason], code=NO_SPEECH_DETECTED)
        if not language.decided:
            return await registry.transcribe_local(path, language.code or self.recording_route)
        return await transcribe_turn_in(registry, path, language.code, session)

    def language_of(self, turn) -> str | None:
        return self._plan[_span(turn)].code

    def speaker_languages(self) -> dict[str, str]:
        return self._speakers
