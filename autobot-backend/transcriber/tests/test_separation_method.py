# Copyright 2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How a transcript version's speakers were separated is kept with it (#23944)."""

import json
from unittest.mock import AsyncMock

import pytest

from media.audio.diarization_service import SpeakerSegment, SpeakerTurns
from transcriber.database import Database
from transcriber.draft import Draft, run_separation, store_draft


@pytest.mark.asyncio
async def test_the_method_is_stored_with_the_version_and_goes_with_the_recording(monkeypatch, tmp_path):
    turns = SpeakerTurns([SpeakerSegment("SPEAKER_00", 0.0, 1.0)])
    turns.method = {"windows": 3, "link_distance": 0.35, "requested_speakers": 5}
    monkeypatch.setattr("transcriber.draft._wav_seconds", lambda _path: 1.0)
    separation = await run_separation(AsyncMock(diarize=AsyncMock(return_value=turns)), "audio.wav")
    db = Database(str(tmp_path / "t.db"))
    await db.connect()
    project = await db.create_project("P", "", "u1")
    recording = await db.create_recording(project, "a.wav", str(tmp_path / "a.wav"), "u1")

    version, _ = await store_draft(db, recording, Draft([], separation), "en")

    rows = await (await db._db().execute("SELECT recording_id, version, method FROM separation_runs")).fetchall()
    assert [(r[0], r[1], json.loads(r[2])) for r in rows] == [(recording, version, turns.method)]
    assert (await db.get_recording(recording))["separation_windows"] is None  # not the shown version yet
    await db._db().execute("UPDATE recordings SET transcript_version=? WHERE id=?", (version, recording))
    await db._db().commit()  # deleting takes a connection of its own, which an open write would lock out
    assert (await db.get_recording(recording))["separation_windows"] == 3
    assert (await db.get_recording(recording))["separation_requested_speakers"] == 5
    assert [r["separation_windows"] for r in await db.list_recordings(project)] == [3]
    await db.delete_recording(recording)
    cur = await db._db().execute("SELECT COUNT(*) FROM separation_runs")
    assert (await cur.fetchone())[0] == 0
    await db.close()
