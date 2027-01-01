# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The meeting set: rights before use, numbers only, and no score for a set read in part (#23654).

Every name, sentence and time here is invented.
"""

import json
import logging
import math
import struct
import types
import wave
from unittest.mock import AsyncMock

import pytest

from eval.speech.meeting_set import SetUnreadable, load_set
from eval.speech.meetings import measure_meetings
from eval.speech.report import emit
from media.audio import recorded_model
from media.audio.diarization_service import SpeakerSegment
from transcriber.draft import Draft, DraftSegment, SeparationResult
from transcriber.orchestrator import TranscriberOrchestrator
from voice_processing.providers import SpeechProvider, SpeechProviderRegistry, TranscriptSegment

_RIGHTS = {"public": True, "restricted": False, "reuse_terms": "t", "voice_basis": "b", "human_corrected": True}
_TURNS = [
    {"speaker": "birch", "start": 5.0, "end": 10.0, "text": "three four"},
    {"speaker": "amber", "start": 0.0, "end": 5.0, "text": "one two"},
]


@pytest.fixture(autouse=True)
def _work_dir(tmp_path, monkeypatch):
    """Decoding copies go under the test's own folder, never the data directory."""
    monkeypatch.setenv("AUTOBOT_MEDIA_WORK_DIR", str(tmp_path / "work"))


def _set(folder, *changes, training=()):
    """A set of one recording per entry of *changes*, each applied over a usable entry."""
    (folder / "ref.json").write_text(json.dumps({"turns": _TURNS}), encoding="utf-8")
    (folder / "a.wav").write_bytes(b"RIFF")
    usable = {"audio": "a.wav", "reference": "ref.json", **_RIGHTS}
    entries = [{**usable, "meeting": f"m{n}", **change} for n, change in enumerate(changes)]
    manifest = {"recordings": entries, "training_meetings": list(training)}
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return str(folder)


class _Transcriber:
    diarization_service = types.SimpleNamespace(model_name="pyannote/speaker-diarization-community-1")

    def __init__(self, status: str = "ran", failed_turns: int = 0, engine: str | None = "ear", note=None):
        self.status, self.failed_turns, self.engine, self.note = status, failed_turns, engine, note
        expected = types.SimpleNamespace(provider_name="ear", is_external=False)
        self.provider_registry = types.SimpleNamespace(get_all_providers=lambda language: [expected])

    async def measure_file(self, media_path, work_dir, language):
        turns = [
            types.SimpleNamespace(speaker_label=label, start_time=start, end_time=end)
            for label, start, end in (("A", 0.0, 5.0), ("B", 5.0, 10.0))
        ]
        rows = [DraftSegment("B", 5.0, 10.0, "three for"), DraftSegment("A", 0.0, 5.0, "one two")]
        separation = SeparationResult(self.status, turns=turns)
        draft = Draft(rows, separation, engine=self.engine, failed_turns=self.failed_turns, noise_turns=2)
        return draft, [recorded_model.ModelChoice("speech-model", "rev", self.note)], "lv"


def test_the_reference_text_follows_the_order_of_the_turns(tmp_path):
    recordings, skipped = load_set(_set(tmp_path, {}))
    assert recordings[0].text == "one two three four"
    assert skipped == []


@pytest.mark.parametrize(
    "change",
    [
        {"public": False},
        {"restricted": True},
        {"restricted": None},
        {"reuse_terms": ""},
        {"voice_basis": " "},
        {"human_corrected": False},
        {"meeting": ""},
        {"meeting": 7},
        {"meeting": "trained"},
    ],
)
def test_a_recording_that_may_not_be_used_is_skipped_with_a_reason(tmp_path, change):
    recordings, skipped = load_set(_set(tmp_path, change, training=["trained"]))
    assert recordings == []
    assert skipped[0]["recording"] == 1 and skipped[0]["reason"]


@pytest.mark.parametrize("listed", [None, "trained", ["trained", 7]])
def test_the_training_meetings_must_be_a_list_of_names(tmp_path, listed):
    manifest = tmp_path / "manifest.json"
    _set(tmp_path, {})
    content = json.loads(manifest.read_text(encoding="utf-8"))
    content["training_meetings"] = listed
    manifest.write_text(json.dumps(content), encoding="utf-8")
    with pytest.raises(SetUnreadable, match="training_meetings"):
        load_set(str(tmp_path))


def test_a_misspelled_training_key_fails_the_set(tmp_path):
    manifest = tmp_path / "manifest.json"
    _set(tmp_path, {})
    text = manifest.read_text(encoding="utf-8").replace("training_meetings", "training_meeting")
    manifest.write_text(text, encoding="utf-8")
    with pytest.raises(SetUnreadable, match="training_meetings"):
        load_set(str(tmp_path))


@pytest.mark.parametrize("times", [(math.nan, 5.0), (0.0, math.nan), (0.0, math.inf), (-1.0, 5.0)])
def test_a_turn_time_that_is_not_a_real_moment_fails_the_set(tmp_path, times):
    folder = _set(tmp_path, {})
    turn = {"speaker": "amber", "start": times[0], "end": times[1], "text": "one"}
    (tmp_path / "ref.json").write_text(json.dumps({"turns": [turn]}), encoding="utf-8")
    with pytest.raises(SetUnreadable, match="malformed turn"):
        load_set(folder)


@pytest.mark.parametrize("change", [{"audio": "gone.wav"}, {"audio": "../a.wav"}, {"reference": "gone.json"}])
def test_a_file_that_cannot_be_read_fails_the_set_without_naming_it(tmp_path, change):
    with pytest.raises(SetUnreadable) as raised:
        load_set(_set(tmp_path, change))
    assert "gone" not in str(raised.value) and "a.wav" not in str(raised.value)


def test_no_folder_is_said(tmp_path):
    with pytest.raises(SetUnreadable, match="AUTOBOT_SPEECH_TEST_SET_DIR"):
        load_set("")


@pytest.mark.asyncio
async def test_rates_are_reported_with_the_models_and_no_words(tmp_path):
    report = await measure_meetings(_Transcriber(), *load_set(_set(tmp_path, {}, {"public": False})))
    assert (report["status"], report["scored"], len(report["skipped"])) == ("incomplete", 1, 1)
    assert report["word_error_rate"] == 0.25
    assert report["speaker_error_rate"] == 0.0
    assert report["skipped"] == [{"recording": 2, "reason": "not recorded as a public, unrestricted meeting"}]
    assert report["reasons"] == ["recording 2 left out: not recorded as a public, unrestricted meeting"]
    assert list(report["separation_model"]) == ["pyannote/speaker-diarization-community-1"]
    row = report["recordings"][0]
    assert (row["engine"], row["language"], row["model_revisions"]) == ("ear", "lv", {"speech-model": "rev"})
    assert row["noise_turns"] == 2
    written = json.dumps(report)
    assert not any(word in written for word in ("three", "birch", "a.wav"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "transcriber, why",
    [
        (_Transcriber(engine="stand-in"), "stand-in transcribed, not the expected ear"),
        (_Transcriber(engine="ear, stand-in"), "ear, stand-in transcribed, not the expected ear"),
        (_Transcriber(engine=None), "no recogniser transcribed, not the expected ear"),
        (_Transcriber(note="language_model_not_installed"), "language_model_not_installed"),
    ],
)
async def test_another_recogniser_or_model_makes_the_run_incomplete(tmp_path, transcriber, why):
    report = await measure_meetings(transcriber, *load_set(_set(tmp_path, {})))
    assert report["status"] == "incomplete"
    assert why in report["reasons"][0]
    assert emit(report, None) == 1


@pytest.mark.asyncio
async def test_a_named_recogniser_is_the_expected_one(tmp_path):
    report = await measure_meetings(_Transcriber(engine="stand-in"), *load_set(_set(tmp_path, {})), {"lv": "stand-in"})
    assert (report["status"], report["reasons"]) == ("complete", [])


def test_a_report_that_cannot_be_saved_is_no_measurement(tmp_path, capsys):
    report = {"status": "complete", "scored": 1}
    assert emit(report, str(tmp_path / "missing" / "report.json")) == 2
    assert capsys.readouterr().out.count('"scored"') == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("transcriber", [_Transcriber(status="failed"), _Transcriber(failed_turns=1)])
async def test_a_recording_processed_in_part_gives_no_rate(tmp_path, transcriber):
    report = await measure_meetings(transcriber, *load_set(_set(tmp_path, {})))
    assert (report["status"], report["scored"], report["not_scored"]) == ("failed", 0, 1)
    assert "word_error_rate" not in report


@pytest.mark.asyncio
async def test_an_empty_set_is_a_failure(tmp_path):
    report = await measure_meetings(_Transcriber(), *load_set(_set(tmp_path)))
    assert report["status"] == "failed"
    assert "word_error_rate" not in report


def test_general_model_only_leaves_a_language_model_out(monkeypatch):
    asked = []
    monkeypatch.setattr(recorded_model, "_configured_pipeline", lambda loader: ("general", None))
    monkeypatch.setattr(recorded_model, "language_speech_model", lambda language: asked.append(language))
    with recorded_model.general_model_only():
        assert recorded_model.recorded_pipeline(lambda: None, "lv") == ("general", None)
    assert asked == []


class _Provider(SpeechProvider):
    """A recogniser that returns the next of *texts* at each call, the last one from then on."""

    supported_languages = ["lv"]

    def __init__(self, name, texts, *, external=False, diarizes=False):
        self._name, self._texts, self.calls = name, list(texts), 0
        self.is_external, self.diarizes = external, diarizes

    @property
    def provider_name(self):
        return self._name

    async def transcribe(self, audio_path, language=None):
        text = self._texts[min(self.calls, len(self._texts) - 1)]
        self.calls += 1
        return [TranscriptSegment(text, 0.0, 1.0, 1.0)]


async def _write_loud_audio(input_path, output_path):
    with wave.open(output_path, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(struct.pack("<2h", 8000, -8000) * 80000)  # ten seconds


def _pipeline(local, external):
    """The real pipeline over two recognisers, *external* being the user's configured choice."""
    registry = SpeechProviderRegistry()
    registry.register("lv", local, priority=3)
    registry.register("lv", external, priority=20)
    registry.declare_opt_in(external, lambda: True)
    orchestrator = object.__new__(TranscriberOrchestrator)
    orchestrator.provider_registry = registry
    orchestrator.ffmpeg_service = types.SimpleNamespace(extract_audio=_write_loud_audio)
    orchestrator.diarization_service = _Transcriber.diarization_service
    turns = [SpeakerSegment("A", 0.0, 5.0), SpeakerSegment("B", 5.0, 10.0)]
    orchestrator._diarize = AsyncMock(return_value=SeparationResult("ran", turns=turns))
    return orchestrator


@pytest.mark.asyncio
@pytest.mark.parametrize("segmentation", ["per_turn", "whole_file"])
@pytest.mark.parametrize("diarizes", [True, False])
async def test_a_measured_recording_is_sent_to_no_external_provider(tmp_path, monkeypatch, segmentation, diarizes):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_SEGMENTATION", segmentation)
    local = _Provider("local-ear", ["one two"])
    external = _Provider("elsewhere", ["one two"], external=True, diarizes=diarizes)
    draft, _models, routing = await _pipeline(local, external).measure_file("in.wav", str(tmp_path), "lv")
    assert external.calls == 0
    assert local.calls and draft.segments and routing == "lv"


@pytest.mark.asyncio
async def test_discarded_text_reaches_no_log(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_SEGMENTATION", "per_turn")
    caplog.set_level(logging.INFO, logger="transcriber.per_turn")
    caplog.set_level(logging.INFO, logger="voice_processing.hallucination_filter")
    local = _Provider("local-ear", ["one two", "[birch reeds]"])  # a bare tag: the filter discards and quotes it
    orchestrator = _pipeline(local, _Provider("elsewhere", ["one two"], external=True))
    report = await measure_meetings(orchestrator, *load_set(_set(tmp_path, {"language": "lv"})))
    assert report["recordings"][0]["noise_turns"] == 1
    assert "dropped as noise" in caplog.text  # the run's log is captured
    assert "birch reeds" not in caplog.text
