# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Version numbers are reserved once, a heartbeat survives a failed write, a video is probed, not guessed."""

import asyncio
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from media.audio.ffmpeg_service import FFmpegService
from transcriber.database import Database
from transcriber.draft import Draft, DraftSegment, SeparationResult, store_draft
from transcriber.models import RecordingOut
from transcriber.orchestrator import TranscriberOrchestrator
from transcriber.video_probe import with_video_probed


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
