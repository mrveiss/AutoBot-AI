# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The round trip reports rates per voice and language, and never passes an empty run (#21362)."""

import types

import pytest

from eval.speech.tts_round_trip import load_sentences, measure_round_trip
from media.audio.recorded_model import ModelChoice, note_used
from testkit.tts_worker_template import load_tts_worker_template
from voice_processing.providers import TranscriptionUnavailableError

_SENTENCES = [
    {"id": "en-1", "language": "en", "kind": "plain", "text": "one two three four"},
    {"id": "lv-1", "language": "lv", "kind": "plain", "text": "viens divi"},
]


class _Worker:
    def __init__(self, health: dict | None, failure: Exception | None = None):
        self._health, self._failure = health, failure

    async def health(self):
        return self._health

    async def synthesize(self, text, voice_id="", language=""):
        if self._failure:
            raise self._failure
        return b"RIFF"


class _Ear:
    """Hears English one word wrong and Latvian right; records that only the local chain was asked."""

    def __init__(self, available: bool = True, names=("local-ear",), note=None, first="local-ear"):
        self.available, self.asked = available, []
        self.names, self.note, self.first = names, note, first

    def get_all_providers(self, language):
        return [types.SimpleNamespace(provider_name=self.first, is_external=False)]

    async def transcribe_local(self, path, language):
        self.asked.append(language)
        if not self.available:
            raise TranscriptionUnavailableError(language, ["none here"])
        text = "one two three for" if language == "en" else "viens divi"
        note_used(ModelChoice("speech-model", "rev", self.note))
        provider = types.SimpleNamespace(provider_name=self.names[(len(self.asked) - 1) % len(self.names)])
        return types.SimpleNamespace(provider=provider, segments=[types.SimpleNamespace(text=text)])


_UP = {"model_loaded": True, "engine": "e", "engine_version": "1.0", "default_voice": "v", "model": "owner/weights"}


@pytest.mark.asyncio
async def test_rates_are_per_voice_and_language_over_every_run():
    ear = _Ear()
    report = await measure_round_trip(_Worker(_UP), ear, _SENTENCES, [""], 3)
    english, latvian = report["results"]
    assert (english["voice"], english["language"], english["word_error_rate"]) == ("v", "en", 0.25)
    assert english["spread"] == {"lowest": 0.25, "highest": 0.25}
    assert latvian["word_error_rate"] == 0.0
    assert (report["status"], report["scored"], report["skipped"]) == ("complete", 6, 0)
    assert report["worker"]["engine_version"] == "1.0"
    assert (report["worker"]["model"], report["worker"]["model_revision"]) == ("owner/weights", "not known")
    assert (english["engines"], english["model_revisions"]) == (["local-ear"], {"speech-model": "rev"})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ear, why",
    [
        (_Ear(first="first-ear"), "local-ear transcribed, not the expected first-ear"),
        (_Ear(names=("local-ear", "local-ear", "stand-in")), "more than one recogniser ran"),
        (_Ear(note="language_model_not_installed"), "language_model_not_installed"),
    ],
)
async def test_another_recogniser_or_model_makes_the_run_incomplete(ear, why):
    report = await measure_round_trip(_Worker(_UP), ear, _SENTENCES, [""], 3)
    assert report["status"] == "incomplete"
    assert any(why in reason for reason in report["reasons"])


@pytest.mark.asyncio
async def test_a_named_recogniser_is_the_expected_one():
    named = {"en": "local-ear", "lv": "local-ear"}
    report = await measure_round_trip(_Worker(_UP), _Ear(first="first-ear"), _SENTENCES, [""], 1, named)
    assert (report["status"], report["reasons"]) == ("complete", [])


@pytest.mark.asyncio
@pytest.mark.parametrize("health", [None, {"model_loaded": False}])
async def test_a_worker_that_cannot_render_is_a_failure_with_no_rate(health):
    report = await measure_round_trip(_Worker(health), _Ear(), _SENTENCES, [""], 1)
    assert report["status"] == "failed"
    assert "zero sentences" in report["reason"]
    assert "results" not in report


@pytest.mark.asyncio
async def test_no_local_recogniser_is_said_and_scores_nothing():
    report = await measure_round_trip(_Worker(_UP), _Ear(available=False), _SENTENCES, [""], 1)
    assert report["status"] == "failed"
    assert "no local recogniser" in report["reason"]
    assert [r["word_error_rate"] for r in report["results"]] == [None, None]


@pytest.mark.asyncio
async def test_renders_that_fail_are_counted_with_their_reason():
    report = await measure_round_trip(_Worker(_UP, TimeoutError()), _Ear(), _SENTENCES, [""], 1)
    assert report["skip_reasons"] == {"could not reach the worker": 2}


def test_the_committed_set_covers_both_languages_with_unpredictable_sentences():
    sentences = load_sentences()
    kinds = {(s["language"], s["kind"]) for s in sentences}
    assert {("en", "unpredictable"), ("lv", "unpredictable"), ("en", "plain"), ("lv", "plain")} <= kinds
    assert len({s["id"] for s in sentences}) == len(sentences)


def test_the_worker_reports_its_engine_release():
    metadata = types.SimpleNamespace(version=lambda name: f"{name}-9", PackageNotFoundError=KeyError)
    worker = load_tts_worker_template({"_engine_version"}, provide={"metadata": metadata})
    assert worker["_engine_version"]() == "pocket-tts-9"
