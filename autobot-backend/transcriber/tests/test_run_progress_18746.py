# Copyright 2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Stage and share done of a transcription run (#18746). Redis is a dict; no model, ffmpeg or network."""

import asyncio
import json
import math
import struct
import wave
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

import pytest
import pytest_asyncio

from media.audio.chunked_transcription import watching_pieces
from media.audio.diarization_service import SpeakerSegment
from transcriber import run_progress
from transcriber.database import Database
from transcriber.orchestrator import TranscriberOrchestrator
from voice_processing.providers import SpeechProvider, SpeechProviderRegistry, TranscriptSegment
from voice_processing.providers.whisper_provider import WhisperProvider


class FakeRedis:
    def __init__(self):
        self.entries, self.expiries = {}, {}

    async def set(self, key, value, ex=None):
        self.entries[key], self.expiries[key] = value, ex

    async def get(self, key):
        return self.entries.get(key)


@pytest.fixture
def redis(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(run_progress, "get_async_redis_client", AsyncMock(return_value=fake))
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_PROGRESS_WRITE_SECONDS", "0.1")
    return fake


@pytest.fixture
def states(monkeypatch):
    """Every ``(stage, percent)`` a run reports, in order."""
    seen = []
    monkeypatch.setattr(run_progress.RunProgress, "_changed", lambda self: seen.append((self._stage, self._percent)))
    return seen


def _tone(path, seconds, rate=16_000):
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        samples = (int(9000 * math.sin(i / 6)) for i in range(int(rate * seconds)))
        out.writeframes(b"".join(struct.pack("<h", s) for s in samples))
    return str(path)


async def _written(progress):
    await progress._writer
    return await run_progress.read_progress(1, 1, 1.0)


@pytest.mark.asyncio
async def test_the_number_never_goes_down_and_never_reaches_100(states):
    progress = run_progress.RunProgress(1, 1)
    progress.set_duration(10.0)
    for seconds in (4.0, 10.0, 2.0, 6.0):
        progress.done(seconds)
    assert [percent for _stage, percent in states] == [40, None, 60]


@pytest.mark.asyncio
async def test_a_pass_that_failed_withdraws_its_number(states):
    progress = run_progress.RunProgress(1, 1)
    progress.set_duration(10.0)
    progress.done(4.0)
    progress.done(None)
    assert [percent for _stage, percent in states] == [40, None]


@pytest.mark.asyncio
async def test_a_superseded_run_writes_only_its_own_entry(redis):
    older, newer = run_progress.RunProgress(1, 1), run_progress.RunProgress(1, 2)
    newer.stage(run_progress.STAGE_SEPARATING)
    await newer._writer
    older.stage(run_progress.STAGE_SAVING)
    await older._writer
    assert await run_progress.read_progress(1, 2, 1.0) == {"stage": "separating"}


@pytest.mark.asyncio
async def test_writes_are_spaced_the_latest_state_wins_and_the_entry_expires(redis, monkeypatch):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_PROGRESS_TTL_SECONDS", "120")
    writes = []
    original = redis.set

    async def counted(key, value, ex=None):
        writes.append(json.loads(value))
        await original(key, value, ex)

    redis.set = counted
    progress = run_progress.RunProgress(1, 1)
    progress.set_duration(10.0)
    progress.stage(run_progress.STAGE_TRANSCRIBING)
    await asyncio.sleep(0)  # the first write goes out at once
    for seconds in (1.0, 2.0, 3.0):
        progress.done(seconds)
    assert await _written(progress) == {"stage": "transcribing", "percent": 30}
    assert writes == [{"stage": "transcribing"}, {"stage": "transcribing", "percent": 30}]
    assert list(redis.expiries.values()) == [120]


@pytest.mark.asyncio
async def test_redis_being_down_neither_raises_nor_repeats_the_warning(monkeypatch):
    monkeypatch.setattr(run_progress, "get_async_redis_client", AsyncMock(return_value=None))
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_PROGRESS_WRITE_SECONDS", "0.1")
    warning = MagicMock()
    monkeypatch.setattr(run_progress.logger, "warning", warning)
    progress = run_progress.RunProgress(1, 1)
    for name in (run_progress.STAGE_SEPARATING, run_progress.STAGE_SAVING):
        progress.stage(name)
        await progress._writer
    assert warning.call_count == 1
    assert await run_progress.read_progress(1, 1, 1.0) == {}


@pytest.mark.asyncio
async def test_a_write_that_hangs_does_not_hold_the_run(monkeypatch):
    async def never(**_kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(run_progress, "get_async_redis_client", never)
    with run_progress.tracking_run(1, 1):
        writer = run_progress._current.get()._writer
        run_progress.report_stage(run_progress.STAGE_SAVING)
    await asyncio.gather(writer, return_exceptions=True)
    assert writer.cancelled()


@pytest.mark.parametrize(
    "stored",
    ['{"stage": "dancing", "percent": 5}', "not json", '{"stage": "saving", "percent": 100}'],
)
@pytest.mark.asyncio
async def test_an_entry_that_cannot_be_true_is_not_passed_on(redis, stored):
    await redis.set(run_progress._key(1, 1), stored)
    assert "percent" not in await run_progress.read_progress(1, 1, 1.0)


@pytest.mark.asyncio
async def test_turns_are_counted_no_further_than_the_next_turn_starts(states):
    turns = [SpeakerSegment("A", 0.0, 8.0), SpeakerSegment("B", 2.0, 3.0), SpeakerSegment("A", 9.0, 10.0)]
    with run_progress.tracking_run(1, 1):
        run_progress.report_duration(10.0)
        assert list(run_progress.reporting_turns(turns)) == turns
    assert [percent for stage, percent in states if stage == "transcribing"] == [None, 20, 80]


def test_a_long_file_reports_each_finished_piece_and_withdraws_on_failure(tmp_path, monkeypatch):
    provider, path = WhisperProvider(), _tone(tmp_path / "a.wav", 2)
    spans, heard = [(0.0, 1.0), (1.0, 2.0)], []
    monkeypatch.setattr(provider, "_segments_of", MagicMock(return_value=[]))
    with watching_pieces(heard.append):
        provider._segments_by_piece(None, path, "en", spans)
    assert heard == [1.0, 2.0]

    heard.clear()
    monkeypatch.setattr(provider, "_segments_of", MagicMock(side_effect=[[], RuntimeError("boom")]))
    with watching_pieces(heard.append), pytest.raises(RuntimeError):
        provider._segments_by_piece(None, path, "en", spans)
    assert heard == [1.0, None]


@pytest.mark.asyncio
async def test_pieces_heard_in_a_worker_thread_give_a_number(tmp_path, monkeypatch, states):
    provider, path = WhisperProvider(), _tone(tmp_path / "a.wav", 2)
    monkeypatch.setattr(provider, "_segments_of", MagicMock(return_value=[]))
    with run_progress.tracking_run(1, 1):
        run_progress.report_duration(2.0)
        with run_progress.transcribing_whole_file():
            await asyncio.to_thread(provider._segments_by_piece, None, path, "en", [(0.0, 1.0), (1.0, 2.0)])
    assert states[-2:] == [("transcribing", None), ("transcribing", 50)]


@pytest_asyncio.fixture
async def db(tmp_path):
    store = Database(str(tmp_path / "t.db"))
    await store.connect()
    yield store
    await store.close()


async def _run_of_two_turns(db, tmp_path, turns=None, diarizes=False):
    project = await db.create_project("p", "", "u")
    rid = await db.create_recording(project, "a.wav", str(tmp_path / "a.wav"), "u", requested_language="en")
    provider = create_autospec(SpeechProvider, instance=True, spec_set=True)
    type(provider).provider_name = "local"
    provider.is_available.return_value = True
    provider.is_external = False
    if diarizes:
        type(provider).diarizes = True
    provider.transcribe = AsyncMock(return_value=[TranscriptSegment("words", 0.0, 0.0, 0.9)])
    orchestrator = TranscriberOrchestrator(db=db)
    orchestrator.provider_registry = SpeechProviderRegistry()
    orchestrator.provider_registry.register("en", provider)
    orchestrator.ffmpeg_service = MagicMock()
    orchestrator.ffmpeg_service.extract_audio = AsyncMock(
        side_effect=lambda input_path, output_path: _tone(output_path, 4)
    )
    orchestrator.ffmpeg_service.get_audio_duration = AsyncMock(return_value=4.0)
    orchestrator.ffmpeg_service.has_video_stream = AsyncMock(return_value=False)
    orchestrator.diarization_service = MagicMock()
    if turns is None:
        turns = [SpeakerSegment("A", 0.0, 2.0), SpeakerSegment("B", 2.0, 4.0)]
    orchestrator.diarization_service.diarize = AsyncMock(return_value=turns)
    with (
        patch("transcriber.orchestrator.is_diarization_available", return_value=True),
        patch("transcriber.orchestrator._validate_file_path"),
    ):
        await orchestrator.process_recording(rid)


@pytest.mark.asyncio
async def test_a_run_per_turn_reports_its_stages_and_the_share_done(db, tmp_path, monkeypatch, states):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_SEGMENTATION", "per_turn")
    await _run_of_two_turns(db, tmp_path)
    assert states == [
        ("reading", None),
        ("separating", None),
        ("transcribing", None),
        ("transcribing", 50),
        ("saving", None),
    ]


@pytest.mark.asyncio
async def test_a_whole_file_call_reports_no_number(db, tmp_path, monkeypatch, states):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_SEGMENTATION", "whole_file")
    await _run_of_two_turns(db, tmp_path)
    assert states == [("reading", None), ("separating", None), ("transcribing", None), ("saving", None)]


@pytest.mark.asyncio
async def test_a_result_already_in_hand_is_not_reported_as_transcribed_again(db, tmp_path, states):
    """The provider returned the whole file without speakers and separation found no turns: nothing runs twice."""
    await _run_of_two_turns(db, tmp_path, turns=[], diarizes=True)
    assert states == [("reading", None), ("transcribing", None), ("separating", None), ("saving", None)]
