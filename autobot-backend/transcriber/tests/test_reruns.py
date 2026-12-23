# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Running a recording again keeps the earlier transcript and starts one job (#23666)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import pytest_asyncio
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from transcriber.database import Database
from transcriber.deps import authenticate, get_transcriber_db_from_request
from transcriber.draft import Draft, DraftSegment, store_draft
from transcriber.routes.runs import router
from transcriber.separation import SeparationResult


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
    await setup.db.update_segment_text(setup.segment, "corrected text")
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
async def test_another_user_cannot_rerun_or_restore(setup):
    setup.who.id = "u2"
    assert (await setup.client.post(_url(setup), json={})).status_code == 404
    assert (await setup.client.get(_url(setup, "versions"))).status_code == 404
    assert (await setup.client.post(_url(setup, "versions/1/restore"))).status_code == 404
