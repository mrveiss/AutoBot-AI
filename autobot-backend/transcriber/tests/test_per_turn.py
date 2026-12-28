# Copyright 2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Per-turn transcription, speaker changes, overlap, word times and long transcripts (#23662)."""

import math
import struct
import wave
from types import SimpleNamespace
from unittest.mock import AsyncMock, create_autospec

import pytest
import pytest_asyncio
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from media.audio import pipeline
from media.audio.diarization_service import SpeakerSegment
from transcriber import per_turn
from transcriber.ai.context import build_context
from transcriber.database import Database
from transcriber.deps import authenticate, get_transcriber_db_from_request
from transcriber.draft import SeparationResult
from transcriber.export.segments import build_segment_list
from transcriber.knowledge.kb_push import build_segment_documents
from transcriber.orchestrator import TranscriberOrchestrator
from transcriber.per_turn import RecordingRoute, draft_per_turn
from transcriber.routes.transcripts import router
from transcriber.turns import is_overlapping, join_turns, split_at_speaker_changes
from voice_processing.providers import (
    AUTO_LANGUAGE,
    SpeechProvider,
    SpeechProviderRegistry,
    TranscriptionUnavailableError,
    TranscriptSegment,
)


@pytest_asyncio.fixture
async def db(tmp_path):
    store = Database(str(tmp_path / "t.db"))
    await store.connect()
    yield store
    await store.close()


def _tone(path, seconds, rate=16_000):
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        samples = (int(9000 * math.sin(i / 6)) for i in range(int(rate * seconds)))
        out.writeframes(b"".join(struct.pack("<h", s) for s in samples))
    return str(path)


def _provider(name, *, external=False, **kwargs):
    provider = create_autospec(SpeechProvider, instance=True, spec_set=True)
    type(provider).provider_name = name
    provider.is_available.return_value = True
    provider.is_external = external
    provider.transcribe = AsyncMock(**kwargs)
    return provider


def _said(text):
    return [TranscriptSegment(text, 0.0, 0.0, 0.9)]


def _separated(*turns):
    return SeparationResult("ran", turns=[SpeakerSegment(*t) for t in turns])


@pytest.mark.asyncio
async def test_a_change_of_speaker_splits_the_text_between_both_speakers(tmp_path):
    registry = SpeechProviderRegistry()
    registry.register("en", _provider("local", side_effect=[_said("good morning"), _said("thank you")]))
    separation = _separated(("A", 0.0, 2.0), ("B", 2.0, 4.0))
    draft = await draft_per_turn(registry, _tone(tmp_path / "a.wav", 4), separation, RecordingRoute("en", "en"))
    assert [(s.label, s.text, s.start_time) for s in draft.segments] == [
        ("A", "good morning", 0.0),
        ("B", "thank you", 2.0),
    ]


@pytest.mark.asyncio
async def test_a_failed_turn_is_counted_and_the_rest_are_kept(tmp_path):
    registry = SpeechProviderRegistry()
    registry.register("en", _provider("local", side_effect=[RuntimeError("boom"), _said("still here")]))
    separation = _separated(("A", 0.0, 2.0), ("B", 2.0, 4.0))
    draft = await draft_per_turn(registry, _tone(tmp_path / "a.wav", 4), separation, RecordingRoute("en", "en"))
    assert draft.failed_turns == 1
    assert [s.text for s in draft.segments] == ["still here"]


@pytest.mark.asyncio
async def test_an_engine_that_hangs_part_way_fails_the_run_instead_of_cutting_it_short(tmp_path, monkeypatch):
    engine = _provider("local", side_effect=[_said("heard"), pipeline.TranscriptionEngineHung(), _said("later")])
    monkeypatch.setattr(per_turn, "whisper_engine_hung", lambda: engine.transcribe.await_count >= 2)
    registry = SpeechProviderRegistry()
    registry.register("en", engine)
    separation = _separated(("A", 0.0, 2.0), ("B", 2.0, 4.0), ("A", 4.0, 6.0))
    with pytest.raises(TranscriptionUnavailableError):
        await draft_per_turn(registry, _tone(tmp_path / "a.wav", 6), separation, RecordingRoute("en", "en"))
    assert engine.transcribe.await_count == 2


@pytest.mark.asyncio
async def test_one_recording_reaches_at_most_one_external_provider(tmp_path):
    first = _provider("first", external=True, side_effect=[_said("one"), RuntimeError("down")])
    second = _provider("second", external=True, return_value=_said("two"))
    local = _provider("local", return_value=_said("here"))
    registry = SpeechProviderRegistry()
    registry.register("en", first, priority=10)
    registry.register("xx", second, priority=10)
    registry.register("xx", local, priority=1)
    registry.register("en", local, priority=1)
    separation = _separated(("A", 0.0, 2.0), ("B", 2.0, 4.0))

    class Route(RecordingRoute):
        async def transcribe(self, reg, path, turn, session):
            return await reg.transcribe_with_fallback(path, "en" if turn.start_time < 2 else "xx", session)

    for chosen in (first, second):
        registry.declare_opt_in(chosen, lambda: True)
    draft = await draft_per_turn(registry, _tone(tmp_path / "a.wav", 4), separation, Route("en", "en"))
    second.transcribe.assert_not_called()
    assert [s.text for s in draft.segments] == ["one", "here"]


@pytest.mark.asyncio
async def test_overlapping_speech_is_marked(tmp_path):
    registry = SpeechProviderRegistry()
    registry.register("en", _provider("local", return_value=_said("words")))
    separation = _separated(("A", 0.0, 3.0), ("B", 2.0, 4.0))
    draft = await draft_per_turn(registry, _tone(tmp_path / "a.wav", 4), separation, RecordingRoute("en", "en"))
    assert [s.is_overlap for s in draft.segments] == [True, True]


def test_neighbouring_turns_join_without_growing_into_long_blocks():
    turns = [SpeakerSegment("A", 0, 10), SpeakerSegment("A", 10.5, 20), SpeakerSegment("A", 20.2, 40)]
    joined = join_turns(turns, max_gap=1.0, max_seconds=30.0)
    assert [(t.start_time, t.end_time) for t in joined] == [(0, 20), (20.2, 40)]


def test_whole_file_segments_are_cut_at_the_speaker_change_when_words_are_timed():
    words = [{"word": w, "start": float(i), "end": i + 0.9} for i, w in enumerate(["yes", "and", "no"])]
    segment = TranscriptSegment("yes and no", 0.0, 3.0, 0.9, words=words)
    pieces = split_at_speaker_changes(segment, [SpeakerSegment("A", 0, 2), SpeakerSegment("B", 2, 3)], "A")
    assert [(label, piece.text) for label, piece in pieces] == [("A", "yes and"), ("B", "no")]


@pytest.mark.asyncio
async def test_word_times_are_stored_only_when_given_and_long_transcripts_are_not_cut(db):
    pid = await db.create_project("P", "", "u1")
    rid = await db.create_recording(pid, "a.wav", "/tmp/a.wav", "u1")
    speaker = await db.create_speaker(rid, "A", "A", None)
    timed = [{"word": "hello", "start": 0.0, "end": 0.5}]
    await db.create_segment(rid, speaker, 0.0, 0.5, "hello", words=timed)
    for index in range(1, 250):
        await db.create_segment(rid, speaker, float(index), index + 0.5, f"line {index}")
    listed = await db.list_segments(rid)
    assert len(listed) == 250
    assert listed[0]["words"] == timed and listed[1]["words"] is None
    assert len(await build_segment_list(rid, db)) == 250


@pytest.mark.asyncio
async def test_the_transcript_route_returns_every_segment_past_200(db):
    pid = await db.create_project("P", "", "u1")
    rid = await db.create_recording(pid, "a.wav", "/tmp/a.wav", "u1")
    speaker = await db.create_speaker(rid, "A", "A", None)
    for index in range(320):
        await db.create_segment(rid, speaker, float(index), index + 0.5, f"line {index}")
    app = FastAPI()

    def as_caller(request: Request) -> None:
        request.state.user = SimpleNamespace(id="u1", is_admin=False)

    async def the_db():
        return db

    app.dependency_overrides[authenticate] = as_caller
    app.dependency_overrides[get_transcriber_db_from_request] = the_db
    app.include_router(router, prefix="/api/transcriber")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(f"/api/transcriber/recordings/{rid}/transcript")
    assert len(response.json()["segments"]) == 320


@pytest.mark.asyncio
async def test_ai_analysis_and_knowledge_base_read_every_stored_segment(db):
    pid = await db.create_project("P", "", "u1")
    rid = await db.create_recording(pid, "a.wav", "/tmp/a.wav", "u1")
    speaker = await db.create_speaker(rid, "A", "A", None)
    for index in range(320):
        await db.create_segment(rid, speaker, float(index), index + 0.5, f"line {index}", 1.0)

    segments = await build_segment_list(rid, db)
    context = build_context(segments, max_chars=100_000)
    documents = build_segment_documents(rid, "a.wav", segments, "u1")

    assert len(context.splitlines()) == 320 and "line 319" in context
    assert len(documents) == 320
    assert (documents[-1]["metadata"]["start_time"], documents[-1]["metadata"]["end_time"]) == (319.0, 319.5)


class _Cloud:
    """A chosen cloud provider that separates speakers and is down."""

    provider_name = "cloud"
    is_external = True
    diarizes = True

    def __init__(self):
        self.transcribe = AsyncMock(side_effect=RuntimeError("down"))

    def is_available(self):
        return True


@pytest.mark.asyncio
async def test_a_failed_separating_provider_is_replaced_turn_by_turn(tmp_path, monkeypatch):
    heard = [_said("whole file"), _said("first"), _said("second")]
    cloud, local = _Cloud(), _provider("local", side_effect=heard)
    registry = SpeechProviderRegistry()
    registry.register("en", cloud, priority=10)
    registry.register("en", local, priority=1)
    registry.declare_opt_in(cloud, lambda: True)
    orchestrator = TranscriberOrchestrator.__new__(TranscriberOrchestrator)
    orchestrator.provider_registry = registry
    monkeypatch.setattr(orchestrator, "_diarize", AsyncMock(return_value=_separated(("A", 0, 2), ("B", 2, 4))))
    recording = {"requested_language": "en"}
    draft = await orchestrator._build_draft(recording, _tone(tmp_path / "a.wav", 4), "en", "en")
    assert [(s.label, s.text) for s in draft.segments] == [("A", "first"), ("B", "second")]
    assert local.transcribe.await_count == 3  # the discarded whole file, then each turn
    assert cloud.transcribe.await_count == 2  # the whole file and the first turn, then never again


@pytest.mark.asyncio
async def test_a_hang_fails_the_run_even_when_the_engine_answers_again_before_it_is_asked(tmp_path, monkeypatch):
    engine = _provider("local", side_effect=[_said("heard"), pipeline.TranscriptionEngineHung(), _said("later")])
    monkeypatch.setattr(per_turn, "whisper_engine_hung", lambda: False)
    registry = SpeechProviderRegistry()
    registry.register("en", engine)
    separation = _separated(("A", 0, 1), ("B", 1, 2), ("A", 2, 3))
    with pytest.raises(TranscriptionUnavailableError):
        await draft_per_turn(registry, _tone(tmp_path / "a.wav", 3), separation, RecordingRoute("en", "en"))


@pytest.mark.parametrize("text", ["你好世界", "你 好世 界"])
def test_a_split_keeps_the_spacing_of_the_engine(text):
    words = [{"word": w, "start": float(i), "end": i + 1.0} for i, w in enumerate("你好世界")]
    segment = TranscriptSegment(text, 0.0, 4.0, 0.9, words=words)
    pieces = split_at_speaker_changes(segment, [SpeakerSegment("A", 0, 2), SpeakerSegment("B", 2, 4)], "A")
    assert [p.text for _, p in pieces] == [text[: text.index("世")].strip(), text[text.index("世") :]]


def _italian_only_in_the_cloud(cloud, local):
    """The cloud covers the language the user named; the local engine is registered for undecided audio only."""
    registry = SpeechProviderRegistry()
    registry.register("it", cloud)
    registry.register(AUTO_LANGUAGE, local)
    registry.declare_opt_in(cloud, lambda: True)
    return registry


@pytest.mark.asyncio
async def test_turns_after_a_failed_cloud_turn_use_this_host_when_the_named_language_has_no_local_engine(tmp_path):
    cloud, local = _Cloud(), _provider("local", side_effect=[_said("uno"), _said("due")])
    registry = _italian_only_in_the_cloud(cloud, local)
    separation = _separated(("A", 0.0, 2.0), ("B", 2.0, 4.0))
    draft = await draft_per_turn(registry, _tone(tmp_path / "a.wav", 4), separation, RecordingRoute("it", "it"))
    assert [s.text for s in draft.segments] == ["uno", "due"] and draft.failed_turns == 0
    assert cloud.transcribe.await_count == 1  # it failed one turn and is not asked again


async def _draft_when_the_whole_file_fails(tmp_path, monkeypatch, local, separation):
    orchestrator = TranscriberOrchestrator.__new__(TranscriberOrchestrator)
    orchestrator.provider_registry = _italian_only_in_the_cloud(_Cloud(), local)
    monkeypatch.setattr(orchestrator, "_diarize", AsyncMock(return_value=separation))
    recording = {"id": 1, "requested_language": "it"}
    return await orchestrator._build_draft(recording, _tone(tmp_path / "a.wav", 4), "it", "it")


@pytest.mark.asyncio
async def test_when_no_provider_takes_the_whole_file_the_turns_are_tried(tmp_path, monkeypatch):
    local = _provider("local", side_effect=[_said("uno"), _said("due")])
    turns = _separated(("A", 0, 2), ("B", 2, 4))
    draft = await _draft_when_the_whole_file_fails(tmp_path, monkeypatch, local, turns)
    assert [(s.label, s.text) for s in draft.segments] == [("A", "uno"), ("B", "due")]


@pytest.mark.asyncio
async def test_when_the_whole_file_fails_and_there_are_no_turns_the_run_fails_with_that_reason(tmp_path, monkeypatch):
    local = _provider("local", return_value=_said("never asked"))
    with pytest.raises(TranscriptionUnavailableError) as caught:
        await _draft_when_the_whole_file_fails(tmp_path, monkeypatch, local, SeparationResult("failed"))
    assert caught.value.reasons == ["cloud: RuntimeError"]


@pytest.mark.parametrize(("end", "minimum", "marked"), [(1.0, 0.0, False), (2.5, 0.0, True), (2.5, 1.0, False)])
def test_a_minimum_of_zero_still_needs_some_shared_time(end, minimum, marked):
    assert is_overlapping(0.0, end, [(2.0, 3.0)], minimum) is marked
