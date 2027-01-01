# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The transcriber on the meeting test set: word and speaker-separation error rates (#23654).

Each recording goes through the transcriber's own pipeline on this host: language detection, speaker
separation and transcription. No external provider is sent anything and nothing is stored. The speaker error
is measured on the separation's own turns, overlaps included; the words on the transcript's segments in time
order. The report holds numbers only. See ``meeting_set`` for the folder, and ``speaker_error`` for the measure.

A recording that cannot be processed whole fails the run: no rate is reported for a partly read set. The run is
``incomplete`` when a recording is left out, or when the expected recogniser or speech model did not do all of
the transcribing: those rates are not a baseline for it.

Usage::

    cd autobot-backend
    AUTOBOT_SPEECH_TEST_SET_DIR=<folder> python -m eval.speech.meetings --json report.json
    python -m eval.speech.meetings --set-dir <folder> --general-model   # without the language's own model

``--general-model`` leaves out a language's own model, to compare the two on the same set. ``--recogniser
lv=ENGINE`` names the recogniser meant for a language when it is not the first local one of that language's chain.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import shutil
from dataclasses import dataclass, field

from autobot_shared.async_compat import run_or_schedule
from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger, setup_logging
from autobot_shared.pinned_model_registry import get_pinned_revision
from eval.speech.meeting_set import Recording, SetUnreadable, load_set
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
from eval.speech.speaker_error import SpeakerErrors, Turn, score_speakers
from eval.speech.word_error import WordErrors, count_word_errors
from media.audio.recorded_model import general_model_only
from media.audio.work_dir import decode_work_dir
from transcriber.draft import SEPARATION_RAN

logger = get_logger(__name__)

#: This logger quotes a transcript it discards, and these transcripts must not reach a log.
_QUOTING_LOGGER = "voice_processing.hallucination_filter"
#: Settings that change what is transcribed or how it is cut: recorded, so that two runs can be compared.
SHAPING_SETTINGS = (
    "AUTOBOT_TRANSCRIBER_SEGMENTATION",
    "AUTOBOT_TRANSCRIBER_RECORDED_MODEL",
    "AUTOBOT_TRANSCRIBER_WORD_TIMES",
    "AUTOBOT_TRANSCRIBER_TURN_LANGUAGES",
    "AUTOBOT_TRANSCRIBER_TURN_JOIN_GAP_SECONDS",
    "AUTOBOT_TRANSCRIBER_TURN_MAX_SECONDS",
    "AUTOBOT_TRANSCRIBER_SHORT_TURN_SECONDS",
    "AUTOBOT_TRANSCRIBER_LANGUAGE_ID_MIN_CONFIDENCE",
    "AUTOBOT_TRANSCRIBER_TURN_LANGUAGE_TRIES",
)


class RecordingFailed(RuntimeError):
    """A recording was not processed whole; the message names no file."""


async def _transcribe(orchestrator, recording: Recording):
    """The pipeline's draft of a copy of the audio under a neutral name, so no log names the recording."""
    with decode_work_dir() as work_dir:
        source = os.path.join(work_dir, "source" + recording.audio.suffix.lower())
        await asyncio.to_thread(shutil.copyfile, recording.audio, source)
        return await orchestrator.measure_file(source, work_dir, recording.language)


@contextlib.contextmanager
def _transcripts_kept_from_logs():
    """Within the block the logger that quotes a discarded transcript writes nothing below WARNING."""
    quoting = logging.getLogger(_QUOTING_LOGGER)
    level = quoting.level
    quoting.setLevel(logging.WARNING)
    try:
        yield
    finally:
        quoting.setLevel(level)


async def score_recording(orchestrator, recording: Recording) -> tuple:
    """``(word errors, speaker errors, draft, model choices, language routed on)`` of one recording."""
    draft, choices, language = await _transcribe(orchestrator, recording)
    if draft.separation.status != SEPARATION_RAN:
        raise RecordingFailed(f"speaker separation did not run ({draft.separation.reason})")
    if draft.failed_turns:
        raise RecordingFailed(f"{draft.failed_turns} speaker turns could not be transcribed")
    ordered = sorted(draft.segments, key=lambda s: (s.start_time, s.end_time))
    words = count_word_errors(recording.text, " ".join(s.text for s in ordered))
    found = [Turn(t.speaker_label, t.start_time, t.end_time) for t in draft.separation.turns]
    return words, score_speakers(recording.turns, found), draft, choices, language


def _row(recording: Recording, words: WordErrors, speakers: SpeakerErrors, draft) -> dict:
    return {
        "recording": recording.number,
        "word_error_rate": words.rate,
        "reference_words": words.reference_words,
        "speaker_error_rate": speakers.rate,
        "reference_speakers": len({t.speaker for t in recording.turns}),
        "found_speakers": len({t.speaker_label for t in draft.separation.turns}),
        "noise_turns": draft.noise_turns,  # dropped turns: their words count as deletions
    }


def _totals(words: WordErrors, speakers: SpeakerErrors) -> dict:
    return {
        "word_error_rate": words.rate,
        "speaker_error_rate": speakers.rate,
        "speaker_error_seconds": {
            "missed": speakers.missed,
            "false_alarm": speakers.false_alarm,
            "confusion": speakers.confusion,
            "reference": speakers.reference_seconds,
        },
    }


def _failed(reason: str, scored: int, total: int, skipped: list) -> dict:
    """A failure says how far it got and carries no rate."""
    return {
        "status": STATUS_FAILED,
        "reason": reason,
        "scored": scored,
        "not_scored": total - scored,
        "skipped": skipped,
    }


@dataclass
class _Tally:
    """What the recordings scored so far add up to."""

    words: WordErrors = WordErrors()
    speakers: SpeakerErrors = SpeakerErrors()
    rows: list = field(default_factory=list)
    problems: list = field(default_factory=list)

    async def add(self, orchestrator, recording: Recording, named: dict[str, str]) -> None:
        words, speakers, draft, choices, language = await score_recording(orchestrator, recording)
        expected = await asyncio.to_thread(expected_engine, orchestrator.provider_registry, language, named)
        models, notes = {}, set()
        add_revisions(models, notes, choices)
        engines = [draft.engine] if draft.engine else []  # several engines arrive joined, so never as expected
        self.problems += recogniser_problems(f"recording {recording.number}", engines, notes, expected)
        heard_by = {"language": language, "engine": draft.engine, "expected_engine": expected}
        used = {"model_revisions": models, "model_notes": sorted(notes)}
        self.rows.append({**_row(recording, words, speakers, draft), **heard_by, **used})
        self.words, self.speakers = self.words + words, self.speakers + speakers


def _succeeded(orchestrator, tally: _Tally, skipped: list) -> dict:
    """The report of a set whose every usable recording was scored."""
    separator = orchestrator.diarization_service.model_name
    left_out = [f"recording {entry['recording']} left out: {entry['reason']}" for entry in skipped]
    reasons = left_out + tally.problems
    return {
        "status": STATUS_INCOMPLETE if reasons else STATUS_COMPLETE,
        "reasons": reasons,
        "scored": len(tally.rows),
        "skipped": skipped,
        **_totals(tally.words, tally.speakers),
        "recordings": tally.rows,
        "separation_model": {separator: get_pinned_revision(separator)},
    }


async def measure_meetings(orchestrator, recordings: list[Recording], skipped: list, named: dict | None = None) -> dict:
    """Score every recording; the first that cannot be processed whole fails the run."""
    total = len(recordings) + len(skipped)
    if not recordings:
        return _failed("the set has no recording that may be scored", 0, total, skipped)
    tally = _Tally()
    with _transcripts_kept_from_logs():
        for recording in recordings:
            try:
                await tally.add(orchestrator, recording, named or {})
            except Exception as exc:  # the type only: a message may carry a path or words of the meeting
                why = str(exc) if isinstance(exc, RecordingFailed) else type(exc).__name__
                return _failed(f"recording {recording.number}: {why}", len(tally.rows), total, skipped)
    return _succeeded(orchestrator, tally, skipped)


def _settings(general_model: bool, named: dict[str, str]) -> dict:
    values = {name: env(name) for name in SHAPING_SETTINGS}
    return {**values, "general_model_only": general_model, "named_recognisers": named}


async def _run(args: argparse.Namespace) -> dict:
    try:
        recordings, skipped = load_set(args.set_dir or env("AUTOBOT_SPEECH_TEST_SET_DIR"))
    except SetUnreadable as exc:
        return {"status": STATUS_FAILED, "reason": str(exc), "scored": 0}
    from transcriber.orchestrator import get_transcriber_orchestrator

    named = dict(args.recogniser)
    choice = general_model_only() if args.general_model else contextlib.nullcontext()
    with choice:
        report = await measure_meetings(get_transcriber_orchestrator(), recordings, skipped, named)
    return {**report, "settings": _settings(args.general_model, named)}


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Word and speaker error rates on the meeting test set (#23654)")
    parser.add_argument("--set-dir", help="test set folder (default: AUTOBOT_SPEECH_TEST_SET_DIR)")
    parser.add_argument("--general-model", action="store_true", help="leave out a language's own speech model")
    parser.add_argument("--json", help="also write the report to this file")
    add_recogniser_option(parser)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        report = run_or_schedule(_run(args))
    except Exception as exc:  # no traceback: its message may carry a path of the set
        report = {"status": STATUS_FAILED, "reason": f"the run stopped with {type(exc).__name__}"}
    return emit(report, args.json)


if __name__ == "__main__":
    setup_logging()  # script startup: file logging on (#20894)
    raise SystemExit(main())
