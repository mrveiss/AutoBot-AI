# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Running a recording again keeps the earlier transcript and starts one job (#23666); upgrading the store."""

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import aiosqlite
import pytest
import pytest_asyncio
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from transcriber.database import Database
from transcriber.db_runs import UnconfirmedCorrections
from transcriber.db_schema import MIGRATIONS
from transcriber.deps import authenticate, get_transcriber_db_from_request
from transcriber.draft import Draft, DraftSegment, SeparationResult, store_draft
from transcriber.orchestrator import TranscriberOrchestrator
from transcriber.routes.runs import enqueue_transcription, router


@pytest_asyncio.fixture
async def setup(tmp_path):
    db = Database(str(tmp_path / "t.db"))
    await db.connect()
    pid = await db.create_project("P", "", "u1")
    rid = await db.create_recording(pid, "a.wav", "/tmp/a.wav", "u1")
    speaker = await db.create_speaker(rid, "SPEAKER_00", "SPEAKER_00", None)
    segment = await db.create_segment(rid, speaker, 0.0, 1.0, "first text")
    await db.update_recording_status(rid, "complete")
    app = FastAPI()
    who = SimpleNamespace(id="u1", is_admin=False)

    def as_caller(request: Request) -> None:
        request.state.user = who

    async def the_db():
        return db

    app.dependency_overrides[authenticate] = as_caller
    app.dependency_overrides[get_transcriber_db_from_request] = the_db
    app.include_router(router, prefix="/api/transcriber")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield SimpleNamespace(client=client, db=db, rid=rid, segment=segment, who=who)
    await db.close()


def _url(ctx, tail="rerun"):
    return f"/api/transcriber/recordings/{ctx.rid}/{tail}"


@pytest.mark.asyncio
async def test_two_requests_at_once_start_one_job(setup):
    task = MagicMock()
    with patch("tasks.transcriber_tasks.transcribe_recording", task):
        first, second = await asyncio.gather(
            setup.client.post(_url(setup), json={}), setup.client.post(_url(setup), json={})
        )
    assert sorted([first.status_code, second.status_code]) == [202, 409]
    task.delay.assert_called_once_with(setup.rid)


@pytest.mark.asyncio
async def test_corrections_need_confirmation_and_stay_recoverable(setup):
    await setup.db.update_segment_text(setup.segment, "corrected text", expected_text="first text")
    with patch("tasks.transcriber_tasks.transcribe_recording", MagicMock()):
        refused = await setup.client.post(_url(setup), json={})
        accepted = await setup.client.post(_url(setup), json={"confirm": True, "expected_speakers": 2})
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "confirm_corrections"
    assert accepted.status_code == 202
    run_id = await setup.db.claim_run(setup.rid, 1.0)
    draft = Draft([DraftSegment("SPEAKER_00", 0.0, 1.0, "second text")], SeparationResult("ran"))
    version, speakers = await store_draft(setup.db, setup.rid, draft, "en")
    done = {"language": "en", "speaker_count": speakers, "process_seconds": 1.0, "engine": "e"}
    assert await setup.db.publish_run(setup.rid, run_id, version, done)
    assert [s["text"] for s in await setup.db.list_segments(setup.rid)] == ["second text"]
    restored = await setup.client.post(_url(setup, "versions/1/restore"))
    assert restored.status_code == 200
    assert [s["text"] for s in await setup.db.list_segments(setup.rid)] == ["corrected text"]


@pytest.mark.asyncio
async def test_a_failed_run_leaves_the_earlier_transcript(setup):
    with patch("tasks.transcriber_tasks.transcribe_recording", MagicMock()):
        await setup.client.post(_url(setup), json={})
    run_id = await setup.db.claim_run(setup.rid, 1.0)
    await setup.db.fail_run(setup.rid, run_id, "RuntimeError", "failed", 1.0)
    recording = await setup.db.get_recording(setup.rid)
    assert recording["status"] == "error" and recording["has_transcript"]
    assert [s["text"] for s in await setup.db.list_segments(setup.rid)] == ["first text"]


@pytest.mark.asyncio
async def test_an_abandoned_run_can_be_taken_over_and_its_late_result_is_ignored(setup):
    await setup.db.update_recording_status(setup.rid, "pending")
    old_run = await setup.db.claim_run(setup.rid, 0.0)  # its worker then dies: no further heartbeat
    with patch("tasks.transcriber_tasks.transcribe_recording", MagicMock()):
        assert (await setup.client.post(_url(setup), json={})).status_code == 202
    await setup.db.claim_run(setup.rid, 2.0)
    done = {"language": None, "speaker_count": 1, "process_seconds": 1.0, "engine": None}
    assert not await setup.db.publish_run(setup.rid, old_run, 9, done)


@pytest.mark.asyncio
async def test_a_broker_failure_shows_on_the_recording(setup):
    task = MagicMock()
    task.delay.side_effect = ConnectionError("no broker")
    with patch("tasks.transcriber_tasks.transcribe_recording", task):
        response = await setup.client.post(_url(setup), json={})
    assert response.json()["status"] == "error"
    assert response.json()["failure_stage"] == "QueueUnavailable"


@pytest.mark.asyncio
async def test_a_run_the_queue_lost_can_be_cancelled_and_its_late_task_finds_nothing_to_do(setup):
    with patch("tasks.transcriber_tasks.transcribe_recording", MagicMock()):
        await setup.client.post(_url(setup), json={})
    cancelled = await setup.client.post(_url(setup, "cancel-queued"))
    assert cancelled.status_code == 200
    assert (cancelled.json()["status"], cancelled.json()["failure_stage"]) == ("complete", None)
    assert await setup.db.claim_run(setup.rid, 1.0) is None
    again = await setup.client.post(_url(setup, "cancel-queued"))
    assert again.status_code == 409 and again.json()["detail"]["code"] == "not_queued"


@pytest.mark.asyncio
async def test_cancelling_a_first_run_says_so_and_a_running_one_is_not_cancelled(setup):
    pid = await setup.db.create_project("Q", "", "u1")
    fresh = await setup.db.create_recording(pid, "b.wav", "/tmp/b.wav", "u1")
    await setup.db.update_recording_fields(fresh, run_requested_at=1.0)
    assert await setup.db.cancel_queued_run(fresh)
    recording = await setup.db.get_recording(fresh)
    assert (recording["status"], recording["failure_stage"]) == ("error", "Cancelled")

    await setup.db.update_recording_status(setup.rid, "pending")
    await setup.db.update_recording_fields(setup.rid, run_requested_at=1.0)
    await setup.db.claim_run(setup.rid, 2.0)
    assert not await setup.db.cancel_queued_run(setup.rid)


@pytest.mark.asyncio
async def test_a_run_queued_while_a_cancellation_is_refused_keeps_its_transcript_state(setup, monkeypatch):
    """The answer is chosen in one statement: a run queued right after it is not cancelled by a second one."""
    window = {"now": 1.0, "stale_after": 1.0, "stuck_after": 1.0, "expected_speakers": None, "language": None}
    change = setup.db._change

    async def then_queue(sql, params):
        changed = await change(sql, params)
        monkeypatch.setattr(setup.db, "_change", change)
        await setup.db.queue_run(setup.rid, **window)
        return changed

    monkeypatch.setattr(setup.db, "_change", then_queue)
    assert not await setup.db.cancel_queued_run(setup.rid)
    recording = await setup.db.get_recording(setup.rid)
    assert (recording["status"], recording["failure_stage"]) == ("pending", None)


@pytest.mark.asyncio
async def test_another_user_cannot_rerun_or_restore(setup):
    setup.who.id = "u2"
    assert (await setup.client.post(_url(setup), json={})).status_code == 404
    assert (await setup.client.get(_url(setup, "versions"))).status_code == 404
    assert (await setup.client.post(_url(setup, "cancel-queued"))).status_code == 404
    assert (await setup.client.post(_url(setup, "versions/1/restore"))).status_code == 404


async def _version_two_store(path, *, extra: str = "") -> None:
    """A store as the released schema left it, holding one recording, optionally partly upgraded."""
    async with aiosqlite.connect(path) as conn:
        await conn.executescript(MIGRATIONS[0][1] + MIGRATIONS[1][1] + extra)
        await conn.executescript(
            "CREATE TABLE _schema_migrations (version INTEGER PRIMARY KEY, applied_at TIMESTAMP);"
            "INSERT INTO _schema_migrations (version) VALUES (1), (2);"
            "INSERT INTO projects (name, user_id) VALUES ('P', 'u1');"
            "INSERT INTO recordings (project_id, filename, filepath, user_id) VALUES (1, 'a.mp4', '/tmp/a', 'u1');"
            "INSERT INTO segments (recording_id, start_time, end_time, text) VALUES (1, 0, 1, 'kept');"
        )
        await conn.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("partly", ["", "ALTER TABLE recordings ADD COLUMN separation_status TEXT;"])
async def test_an_old_store_with_rows_is_upgraded_even_after_an_interrupted_attempt(tmp_path, partly):
    await _version_two_store(tmp_path / "old.db", extra=partly)
    db = Database(str(tmp_path / "old.db"))
    await db.connect()
    recording = await db.get_recording(1)
    assert recording["has_video"] is None and recording["separation_reason"] is None
    assert [s["text"] for s in await db.list_segments(1)] == ["kept"]
    assert [(v["version"], v["is_current"]) for v in await db.list_versions(1)] == [(1, 1)]
    await db.close()


@pytest.mark.asyncio
async def test_two_connections_upgrading_at_once_both_succeed(tmp_path):
    await _version_two_store(tmp_path / "old.db")
    both = [Database(str(tmp_path / "old.db")) for _ in range(2)]
    await asyncio.gather(*(db.connect() for db in both))
    cur = await both[0]._db().execute("SELECT COUNT(*), MAX(version) FROM _schema_migrations")
    assert tuple(await cur.fetchone()) == (len(MIGRATIONS), len(MIGRATIONS))
    for db in both:
        await db.close()


@pytest.mark.asyncio
async def test_an_abandoned_run_that_finishes_before_the_new_worker_claims_is_not_shown(setup):
    await setup.db.update_recording_status(setup.rid, "pending")
    old_run = await setup.db.claim_run(setup.rid, 0.0)
    with patch("tasks.transcriber_tasks.transcribe_recording", MagicMock()):
        assert (await setup.client.post(_url(setup), json={})).status_code == 202
    done = {"language": None, "speaker_count": 1, "process_seconds": 1.0, "engine": None}
    assert not await setup.db.publish_run(setup.rid, old_run, 9, done)
    assert (await setup.db.get_recording(setup.rid))["status"] == "pending"


@pytest.mark.asyncio
async def test_each_version_shows_the_metadata_of_the_run_that_made_it(setup):
    await setup.db.keep_current_version(setup.rid)
    with patch("tasks.transcriber_tasks.transcribe_recording", MagicMock()):
        await setup.client.post(_url(setup), json={})
    run_id = await setup.db.claim_run(setup.rid, 1.0)
    draft = Draft([DraftSegment("SPEAKER_00", 0.0, 1.0, "second")], SeparationResult("ran"))
    version, speakers = await store_draft(setup.db, setup.rid, draft, "en")
    done = {"language": "en", "speaker_count": speakers, "process_seconds": 1.0, "engine": "e"}
    assert await setup.db.publish_run(setup.rid, run_id, version, {**done, "speech_model": "larger"})
    assert (await setup.db.get_recording(setup.rid))["speech_model"] == "larger"
    await setup.client.post(_url(setup, "versions/1/restore"))
    restored = await setup.db.get_recording(setup.rid)
    assert restored["speech_model"] is None and restored["language_detected"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path_ok,error,stage", [(False, ValueError, "ValueError"), (True, asyncio.CancelledError, "Cancelled")]
)
async def test_a_run_that_is_refused_or_cancelled_is_recorded_as_failed(setup, path_ok, error, stage):
    await setup.db.update_recording_status(setup.rid, "pending")
    check = MagicMock(side_effect=None if path_ok else ValueError("outside the store"))
    orchestrator = TranscriberOrchestrator(db=setup.db)
    with patch("transcriber.orchestrator._validate_file_path", check):
        with patch.object(orchestrator, "_extract_audio", side_effect=asyncio.CancelledError):
            with pytest.raises(error):
                await orchestrator.process_recording(setup.rid)
    recording = await setup.db.get_recording(setup.rid)
    assert recording["status"] == "error" and recording["failure_stage"] == stage


@pytest.mark.asyncio
@pytest.mark.parametrize("beat", [None, 0.0])
async def test_an_abandoned_run_does_not_block_a_restore_and_cannot_publish_over_it(setup, beat):
    await setup.db.keep_current_version(setup.rid)
    await setup.db.update_recording_status(setup.rid, "pending")
    run_id = await setup.db.claim_run(setup.rid, 0.0)
    if beat is None:
        await setup.db._db().execute("UPDATE recordings SET heartbeat_at=NULL WHERE id=?", (setup.rid,))
        await setup.db._db().commit()
    restored = await setup.client.post(_url(setup, "versions/1/restore"))
    assert restored.status_code == 200 and restored.json()["status"] == "complete"
    done = {"language": None, "speaker_count": 1, "process_seconds": 1.0, "engine": None}
    assert not await setup.db.publish_run(setup.rid, run_id, 9, done)


@pytest.mark.asyncio
async def test_a_run_with_a_fresh_heartbeat_still_blocks_a_restore(setup):
    await setup.db.keep_current_version(setup.rid)
    await setup.db.update_recording_status(setup.rid, "pending")
    await setup.db.claim_run(setup.rid, time.time())
    assert (await setup.client.post(_url(setup, "versions/1/restore"))).status_code == 409


@pytest.mark.asyncio
async def test_a_slow_broker_failure_does_not_touch_the_run_that_replaced_it(setup):
    window = {"stale_after": 1.0, "stuck_after": 1.0, "expected_speakers": None, "language": None}
    lost = await setup.db.queue_run(setup.rid, now=1.0, **window)
    assert await setup.db.cancel_queued_run(setup.rid)
    current = await setup.db.queue_run(setup.rid, now=2.0, **window)
    task = MagicMock()
    task.delay.side_effect = ConnectionError("no broker")
    with patch("tasks.transcriber_tasks.transcribe_recording", task):
        assert not await enqueue_transcription(setup.db, setup.rid, lost)
        assert (await setup.db.get_recording(setup.rid))["status"] == "pending"
        assert not await enqueue_transcription(setup.db, setup.rid, current)
    assert (await setup.db.get_recording(setup.rid))["status"] == "error"


@pytest.mark.asyncio
async def test_a_correction_made_just_before_the_run_is_queued_is_asked_about(setup):
    await setup.db.update_segment_text(setup.segment, "typed", expected_text="first text")
    window = {"now": 1.0, "stale_after": 1.0, "stuck_after": 1.0, "expected_speakers": None, "language": None}
    with pytest.raises(UnconfirmedCorrections) as asked:
        await setup.db.queue_run(setup.rid, **window, confirmed=False)
    assert asked.value.counts["edited_segments"] == 1
    assert (await setup.db.get_recording(setup.rid))["status"] == "complete"


@pytest.mark.asyncio
@pytest.mark.parametrize("upgraded", [True, False])
async def test_a_result_without_speech_from_before_versions_survives_a_cancelled_rerun(tmp_path, upgraded):
    await _version_two_store(tmp_path / "old.db")
    async with aiosqlite.connect(tmp_path / "old.db") as conn:
        await conn.executescript("DELETE FROM segments; UPDATE recordings SET status='complete';")
        await conn.commit()
    db = Database(str(tmp_path / "old.db"))
    await db.connect()
    if not upgraded:  # a result the upgrade did not list is listed when a rerun is asked for
        await db._db().execute("DELETE FROM transcript_versions")
        await db._db().commit()
        await db.keep_current_version(1)
    assert [v["version"] for v in await db.list_versions(1)] == [1]
    window = {"stale_after": 1.0, "stuck_after": 1.0, "expected_speakers": None, "language": None}
    await db.queue_run(1, now=1.0, **window)
    assert await db.cancel_queued_run(1)
    assert (await db.get_recording(1))["status"] == "complete"
    await db.close()
