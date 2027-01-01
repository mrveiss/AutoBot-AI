# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Version numbers are reserved once, a heartbeat survives a failed write, a video is probed, not guessed."""

import asyncio
import sqlite3
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from media.audio.ffmpeg_service import FFmpegService
from transcriber.database import Database
from transcriber.draft import Draft, DraftSegment, SeparationResult, store_draft
from transcriber.models import RecordingOut
from transcriber.orchestrator import TranscriberOrchestrator
from transcriber.video_probe import with_video_probed
from voice_processing.providers import TranscriptionUnavailableError


@pytest_asyncio.fixture
async def ctx(tmp_path):
    db = Database(str(tmp_path / "t.db"))
    await db.connect()
    pid = await db.create_project("P", "", "u1")
    rid = await db.create_recording(pid, "a.webm", str(tmp_path / "a.webm"), "u1")
    yield db, rid
    await db.close()


@pytest.mark.asyncio
async def test_two_runs_reserving_at_once_get_different_versions(ctx):
    db, rid = ctx
    versions = await asyncio.gather(*(db.next_version(rid) for _ in range(4)))
    assert sorted(versions) == [2, 3, 4, 5]  # version one is the shown one


@pytest.mark.asyncio
async def test_one_failed_heartbeat_write_does_not_end_the_heartbeat(monkeypatch):
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_HEARTBEAT_SECONDS", "1.0")  # the shortest one allowed
    beaten_again = asyncio.Event()

    async def write(*_args):
        if orchestrator.db.heartbeat.await_count == 1:
            raise OSError("locked")
        beaten_again.set()

    orchestrator = TranscriberOrchestrator.__new__(TranscriberOrchestrator)
    orchestrator.db = AsyncMock()
    orchestrator.db.heartbeat = AsyncMock(side_effect=write)

    beat = asyncio.create_task(orchestrator._heartbeats(1, 1))
    try:
        await asyncio.wait_for(beaten_again.wait(), timeout=5)
    finally:
        beat.cancel()


@pytest.mark.asyncio
async def test_a_webm_is_unknown_until_probed_and_the_answer_is_kept(ctx, monkeypatch):
    db, rid = ctx
    recording = await db.get_recording(rid)
    assert recording["has_video"] is None and RecordingOut(**recording).has_video is False

    monkeypatch.setattr(FFmpegService, "has_video_stream", AsyncMock(return_value=None))
    assert (await with_video_probed(db, recording))["has_video"] is None
    monkeypatch.setattr(FFmpegService, "has_video_stream", AsyncMock(return_value=False))
    assert (await with_video_probed(db, recording))["has_video"] == 0
    assert (await db.get_recording(rid))["has_video"] == 0


@pytest.mark.asyncio
async def test_a_probe_that_never_answers_does_not_hold_the_request(ctx, monkeypatch):
    db, rid = ctx
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_VIDEO_PROBE_SECONDS", "0.1")
    monkeypatch.setattr(FFmpegService, "has_video_stream", lambda *_: asyncio.Event().wait())
    recording = await db.get_recording(rid)
    assert (await asyncio.wait_for(with_video_probed(db, recording), 5))["has_video"] is None


@pytest.mark.asyncio
async def test_a_worker_does_not_start_a_run_that_replaced_the_one_it_read(ctx):
    db, rid = ctx
    read = await db.get_recording(rid)
    await db.update_recording_fields(rid, run_requested_at=1.0)
    assert await db.cancel_queued_run(rid)
    window = {"now": 2.0, "stale_after": 1.0, "stuck_after": 1.0, "expected_speakers": None}
    replaced = await db.queue_run(rid, **window, language="de")
    assert await db.claim_run(rid, 3.0, queued_run=read["run_id"]) is None
    assert await db.claim_run(rid, 3.0, queued_run=replaced) == replaced + 1


@pytest.mark.asyncio
async def test_a_first_run_that_fails_mid_store_shows_and_lists_nothing(ctx, monkeypatch):
    db, rid = ctx
    run_id = await db.claim_run(rid, 1.0)
    monkeypatch.setattr(db, "create_segment", AsyncMock())

    async def locked_on_the_second(*args, **kwargs):
        if db.create_segment.await_count > 1:
            raise OSError("database is locked")
        return await Database.create_segment(db, *args, **kwargs)

    db.create_segment.side_effect = locked_on_the_second
    rows = [DraftSegment("SPEAKER_00", float(i), i + 1.0, "half") for i in range(2)]
    with pytest.raises(OSError):
        await store_draft(db, rid, Draft(rows, SeparationResult("ran")), "en")
    await db.fail_run(rid, run_id, "OSError", "failed", 1.0)
    await db.keep_current_version(rid)
    assert await db.list_segments(rid) == [] and await db.list_versions(rid) == []
    assert not (await db.get_recording(rid))["has_transcript"]


@pytest.mark.asyncio
async def test_a_recording_deleted_while_its_file_is_probed_does_not_fail_the_request(ctx, monkeypatch):
    db, rid = ctx
    recording = await db.get_recording(rid)

    async def deleted_meanwhile(*_):
        await db.delete_recording(rid)
        return True

    monkeypatch.setattr(FFmpegService, "has_video_stream", deleted_meanwhile)
    assert await with_video_probed(db, recording) == recording


async def _run_ready_to_publish(db, rid):
    """An orchestrator, a claimed run and its draft."""
    orchestrator = TranscriberOrchestrator.__new__(TranscriberOrchestrator)
    orchestrator.db = db
    run_id = await db.claim_run(rid, 1.0)
    return orchestrator, run_id, Draft([DraftSegment("SPEAKER_00", 0.0, 1.0, "said")], SeparationResult("ran"))


@pytest.mark.asyncio
async def test_a_transcript_is_not_shown_when_it_cannot_be_listed_as_a_version(ctx):
    db, rid = ctx
    orchestrator, run_id, draft = await _run_ready_to_publish(db, rid)
    before = (await db.get_recording(rid))["transcript_version"]
    await db._db().execute(
        "CREATE TRIGGER no_room BEFORE INSERT ON transcript_versions BEGIN SELECT RAISE(FAIL, 'disk full'); END"
    )
    await db._db().commit()
    with pytest.raises(sqlite3.DatabaseError):
        await orchestrator._publish(rid, run_id, draft, [], "en", 0.0)
    recording = await db.get_recording(rid)
    assert (recording["transcript_version"], recording["status"]) == (before, "processing")

    await db._db().execute("DROP TRIGGER no_room")  # contrast: without the fault it is shown and listed
    await db._db().commit()
    assert await orchestrator._publish(rid, run_id, draft, [], "en", 0.0)
    shown = (await db.get_recording(rid))["transcript_version"]
    assert shown in [v["version"] for v in await db.list_versions(rid)]


@pytest.mark.asyncio
async def test_a_failure_to_list_the_speakers_leaves_the_shown_transcript_complete(ctx):
    db, rid = ctx
    orchestrator, run_id, draft = await _run_ready_to_publish(db, rid)
    draft.segments.append(DraftSegment("SPEAKER_01", 1.0, 2.0, "answered"))
    await db._db().execute(  # the first placeholder is written, the second is refused
        "CREATE TRIGGER no_room BEFORE INSERT ON project_speakers WHEN (SELECT COUNT(*) FROM project_speakers) > 0 "
        "BEGIN SELECT RAISE(FAIL, 'disk full'); END"
    )
    await db._db().commit()
    assert await orchestrator._publish(rid, run_id, draft, [], "en", 0.0)
    project = (await db.get_recording(rid))["project_id"]
    assert await db.list_project_speakers(project) == []  # all or none
    assert [s["project_speaker_id"] for s in await db.list_speakers(rid)] == [None, None]
    assert [s["text"] for s in await db.list_segments(rid)] == ["said", "answered"]
    await db.fail_run(rid, run_id, "Cancelled", "late", 1.0)  # a cancellation after publishing changes nothing either
    recording = await db.get_recording(rid)
    assert (recording["status"], recording["failure_stage"]) == ("complete", None)


@pytest.mark.asyncio
async def test_two_first_transcripts_shown_at_once_still_give_the_project_its_placeholders(ctx):
    db, first = ctx
    project = (await db.get_recording(first))["project_id"]
    second = await db.create_recording(project, "b.webm", "/tmp/b.webm", "u1")
    ready = [(rid, *await _run_ready_to_publish(db, rid)) for rid in (first, second)]
    await asyncio.gather(*(o._publish(rid, run, draft, [], "en", 0.0) for rid, o, run, draft in ready))
    assert [p["name"] for p in await db.list_project_speakers(project)] == ["SPEAKER_00"]
    linked = [(await db.list_speakers(rid))[0]["project_speaker_id"] for rid in (first, second)]
    assert len([person for person in linked if person is not None]) == 1  # the later one is left to the user


@pytest.mark.asyncio
async def test_a_run_that_heard_no_speech_is_a_version_that_can_be_shown_again(ctx):
    db, rid = ctx
    orchestrator, run_id, _ = await _run_ready_to_publish(db, rid)
    assert await orchestrator._publish(rid, run_id, Draft([], SeparationResult("ran")), [], "en", 0.0)
    silent = (await db.get_recording(rid))["transcript_version"]
    assert [v["version"] for v in await db.list_versions(rid)] == [silent]

    window = {"stale_after": 1.0, "stuck_after": 1.0, "expected_speakers": None, "language": None}
    await db.queue_run(rid, now=1.0, **window)
    assert await db.cancel_queued_run(rid)
    assert (await db.get_recording(rid))["status"] == "complete"  # its result, though empty, is still there

    await db.queue_run(rid, now=2.0, **window)
    run_id = await db.claim_run(rid, 3.0)
    spoken = Draft([DraftSegment("SPEAKER_00", 0.0, 1.0, "said")], SeparationResult("ran"))
    assert await orchestrator._publish(rid, run_id, spoken, [], "en", 0.0)
    assert await db.restore_version(rid, silent, now=4.0, stale_after=1.0)
    assert await db.list_segments(rid) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("replaced", [True, False])
async def test_a_run_whose_result_is_refused_does_not_report_itself_complete(ctx, monkeypatch, replaced):
    db, rid = ctx
    orchestrator, run_id, draft = await _run_ready_to_publish(db, rid)
    orchestrator.ffmpeg_service = AsyncMock()
    orchestrator.ffmpeg_service.get_audio_duration.return_value = 1.0
    orchestrator.ffmpeg_service.has_video_stream.return_value = False
    monkeypatch.setattr(orchestrator, "_language_for", AsyncMock(return_value=("en", "en")))
    monkeypatch.setattr(orchestrator, "_build_draft", AsyncMock(return_value=draft))
    if replaced:
        await db._db().execute("UPDATE recordings SET run_id=run_id+1 WHERE id=?", (rid,))
        await db._db().commit()
    result = await orchestrator._process_audio(await db.get_recording(rid), run_id, "a.wav", 0.0)
    assert result["status"] == ("superseded" if replaced else "complete")
    assert ("segments_count" in result) is not replaced


@pytest.mark.asyncio
async def test_a_run_that_recognised_little_leaves_the_shown_transcript(ctx, monkeypatch):
    db, rid = ctx
    orchestrator, run_id, draft = await _run_ready_to_publish(db, rid)
    assert await orchestrator._publish(rid, run_id, draft, [], "en", 0.0)
    orchestrator.ffmpeg_service = AsyncMock()
    orchestrator.ffmpeg_service.get_audio_duration.return_value = 10.0
    orchestrator.ffmpeg_service.has_video_stream.return_value = False
    poor = Draft(
        [DraftSegment("SPEAKER_00", 0.0, 1.0, "less")],
        SeparationResult("ran"),
        unrecognised=[[1.0, 10.0, "engine_failed"]],
        recognised_seconds=1.0,
    )
    monkeypatch.setattr(orchestrator, "_language_for", AsyncMock(return_value=("en", "en")))
    monkeypatch.setattr(orchestrator, "_build_draft", AsyncMock(return_value=poor))
    window = {"stale_after": 1.0, "stuck_after": 1.0, "expected_speakers": None, "language": None}
    await db.queue_run(rid, now=2.0, **window)
    run_id = await db.claim_run(rid, 3.0)

    with pytest.raises(TranscriptionUnavailableError):
        await orchestrator._process_audio(await db.get_recording(rid), run_id, "a.wav", 0.0)
    assert [s["text"] for s in await db.list_segments(rid)] == ["said"]
