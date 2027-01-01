# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Is the speech output understood? A recogniser round trip (#21362).

Each sentence of ``tts_sentences.json`` is rendered by the deployed TTS worker and transcribed on this host by
the recognisers for its language, in the transcriber's local order. The word error rate is reported per voice
and per language, over several runs because neural synthesis is not sample-deterministic. The sentences marked
``unpredictable`` cannot be guessed from their context.

The result is a diagnostic. No threshold exists until the measure is compared with a listening test. The run is
``incomplete`` when the expected recogniser or speech model did not do all of the transcribing;
``--recogniser lv=ENGINE`` names the one meant when it is not the first local one of that language's chain.

Usage::

    cd autobot-backend
    python -m eval.speech.tts_round_trip --json report.json
    python -m eval.speech.tts_round_trip --voice alba --voice marius --runs 5
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import aiohttp

from autobot_shared.async_compat import run_or_schedule
from autobot_shared.env_registry import env
from autobot_shared.http_client import close_http_client
from autobot_shared.logging_manager import get_logger, setup_logging
from eval.speech.report import (
    STATUS_COMPLETE,
    STATUS_FAILED,
    STATUS_INCOMPLETE,
    add_recogniser_option,
    add_revisions,
    emit,
    expected_engine,
    recogniser_problems,
)
from eval.speech.word_error import WordErrors, count_word_errors
from media.audio.recorded_model import tracking_models
from voice_processing.providers import TranscriptionUnavailableError

logger = get_logger(__name__)

SENTENCES_PATH = Path(__file__).with_name("tts_sentences.json")
#: The baseline needs the run-to-run spread of at least this many runs.
BASELINE_RUNS = 3
NO_THRESHOLD = "none: the measure has not been compared with a listening test"
UNREACHABLE = "could not reach the worker"
NO_RECOGNISER = "no local recogniser could transcribe"
NOTHING_SCORED = "zero sentences were scored, so nothing was measured"


@dataclass
class Outcome:
    """One sentence in one run: its word errors and what transcribed it, or why it was skipped."""

    sentence: dict
    errors: WordErrors | None = None
    reason: str | None = None
    engine: str | None = None
    models: dict = field(default_factory=dict)
    notes: set = field(default_factory=set)


def load_sentences(path: Path = SENTENCES_PATH) -> list[dict]:
    """The sentence set: ``id``, ``language``, ``kind`` and ``text`` of each."""
    return json.loads(path.read_text(encoding="utf-8"))["sentences"]


async def score_sentence(client, registry, sentence: dict, voice: str, folder: str) -> Outcome:
    """Render *sentence* with *voice*, transcribe it here and count the word errors."""
    try:
        wav = await client.synthesize(sentence["text"], voice_id=voice, language=sentence["language"])
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
        return Outcome(sentence, reason=UNREACHABLE)
    except RuntimeError as exc:
        return Outcome(sentence, reason=f"the worker did not render it ({type(exc).__name__})")
    path = os.path.join(folder, "speech.wav")
    await asyncio.to_thread(Path(path).write_bytes, wav)
    try:
        with tracking_models() as choices:
            heard = await registry.transcribe_local(path, sentence["language"])  # on this host only
    except TranscriptionUnavailableError:
        return Outcome(sentence, reason=NO_RECOGNISER)
    words = " ".join(segment.text for segment in heard.segments)
    outcome = Outcome(sentence, errors=count_word_errors(sentence["text"], words), engine=heard.provider.provider_name)
    add_revisions(outcome.models, outcome.notes, choices)
    return outcome


async def render_runs(client, registry, sentences: list[dict], voice: str, runs: int) -> list[list[Outcome]]:
    """Every sentence with *voice*, *runs* times over."""
    with tempfile.TemporaryDirectory(prefix="tts-round-trip-") as folder:
        return [
            [await score_sentence(client, registry, sentence, voice, folder) for sentence in sentences]
            for _ in range(runs)
        ]


def _pooled(outcomes: list[Outcome]) -> WordErrors:
    return sum((o.errors for o in outcomes if o.errors), WordErrors())


def _rate(errors: WordErrors) -> float | None:
    """The rate, or None when nothing was scored: never 0 or 1 for an empty measurement."""
    return errors.rate if errors.reference_words else None


def summarise(voice: str, language: str, runs: list[list[Outcome]]) -> dict:
    """The word error rate of one voice in one language, per run and overall."""
    per_run = [[o for o in outcomes if o.sentence["language"] == language] for outcomes in runs]
    rates = [_rate(_pooled(outcomes)) for outcomes in per_run]
    measured = [rate for rate in rates if rate is not None]
    every = [o for outcomes in per_run for o in outcomes]
    return {
        "voice": voice,
        "language": language,
        "word_error_rate": _rate(_pooled(every)),
        "word_error_rate_per_run": rates,
        "spread": {"lowest": min(measured), "highest": max(measured)} if len(measured) > 1 else None,
        "scored": sum(1 for o in every if o.errors),
        "skipped": sum(1 for o in every if o.reason),
        "engines": sorted({o.engine for o in every if o.engine}),
        "model_revisions": {model: revision for o in every for model, revision in o.models.items()},
        "model_notes": sorted({note for o in every for note in o.notes}),
    }


def _status(scored: int, skipped: Counter, problems: list[str]) -> dict:
    if not scored:
        why = ", ".join(sorted(skipped)) or "the sentence set is empty"
        return {"status": STATUS_FAILED, "reason": f"{NOTHING_SCORED}: {why}"}
    reasons = [f"{count} renderings skipped: {why}" for why, count in sorted(skipped.items())] + problems
    return {"status": STATUS_INCOMPLETE if reasons else STATUS_COMPLETE, "reasons": reasons}


async def _check_recognisers(registry, results: list[dict], named: dict[str, str]) -> list[str]:
    """Name the expected recogniser in every result and return where another one, or another model, served."""
    problems = []
    for row in results:
        row["expected_engine"] = await asyncio.to_thread(expected_engine, registry, row["language"], named)
        if row["engines"]:  # none: its skips say why
            where = f"voice {row['voice']}, {row['language']}"
            problems += recogniser_problems(where, row["engines"], row["model_notes"], row["expected_engine"])
    return problems


async def _measure_voices(client, registry, sentences: list[dict], voices: list[str], runs: int, default: str):
    """``(results per voice and language, skip reasons)`` of every voice; *default* names the unnamed voice."""
    results, skipped = [], Counter()
    languages = sorted({s["language"] for s in sentences})
    for voice in voices:
        outcomes = await render_runs(client, registry, sentences, voice, runs)
        skipped.update(o.reason for one_run in outcomes for o in one_run if o.reason)
        results.extend(summarise(voice or default, language, outcomes) for language in languages)
    return results, skipped


async def measure_round_trip(client, registry, sentences: list[dict], voices: list[str], runs: int, named=None) -> dict:
    """The report of the round trip; ``status`` is failed when the worker is not there or nothing is scored."""
    health = await client.health()
    if not health or not health.get("model_loaded"):
        why = UNREACHABLE if not health else "the worker has no model loaded"
        return {"status": STATUS_FAILED, "reason": f"{why}; {NOTHING_SCORED}", "scored": 0}
    default = health.get("default_voice") or "worker default (name not reported)"
    results, skipped = await _measure_voices(client, registry, sentences, voices, runs, default)
    problems = await _check_recognisers(registry, results, named or {})
    scored = sum(r["scored"] for r in results)
    recorded_model = env("AUTOBOT_TRANSCRIBER_RECORDED_MODEL")
    return {
        **_status(scored, skipped, problems),
        "runs": runs,
        "sentences_in_set": len(sentences),
        "scored": scored,
        "skipped": sum(skipped.values()),
        "skip_reasons": dict(skipped),
        "worker": _worker_facts(health),
        "settings": {"AUTOBOT_TRANSCRIBER_RECORDED_MODEL": recorded_model, "named_recognisers": named or {}},
        "results": results,
        "threshold": NO_THRESHOLD,
    }


def _worker_facts(health: dict) -> dict:
    """What the worker says it ran with; an older worker reports neither its engine release nor its model."""
    return {
        "engine": health.get("engine", "not reported"),
        "service_version": health.get("version", "not reported"),
        "engine_version": health.get("engine_version", "not reported"),
        "model": health.get("model") or "not reported",  # the repository the loaded weights came from
        "model_revision": "not known",  # the engine loads its weights without naming a revision
        "device": health.get("device", "not reported"),
        "engine_degraded": health.get("engine_degraded"),
    }


async def _run(args: argparse.Namespace) -> dict:
    from services.tts_client import get_tts_client
    from voice_processing.providers import get_speech_provider_registry
    from voice_processing.providers.registry_init import initialize_providers

    initialize_providers()
    try:
        return await measure_round_trip(
            get_tts_client(),
            get_speech_provider_registry(),
            load_sentences(),
            args.voice or [""],
            args.runs,
            dict(args.recogniser),
        )
    finally:
        await close_http_client()


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Speech output intelligibility by recogniser round trip (#21362)")
    parser.add_argument("--voice", action="append", help="voice id; repeatable (default: the worker's own default)")
    parser.add_argument("--runs", type=int, default=BASELINE_RUNS, help="passes over the set (default: %(default)s)")
    parser.add_argument("--json", help="also write the report to this file")
    add_recogniser_option(parser)
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be at least 1")
    return args


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        report = run_or_schedule(_run(args))
    except Exception as exc:  # any crash is "not measured" (exit 2), never a result
        logger.exception("The round trip could not complete")
        report = {"status": STATUS_FAILED, "reason": f"the run stopped with {type(exc).__name__}"}
    return emit(report, args.json)


if __name__ == "__main__":
    setup_logging()  # script startup: file logging on (#20894)
    raise SystemExit(main())
