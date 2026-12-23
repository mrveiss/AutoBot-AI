# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Reassign, split and join segments (#23667)."""

from types import SimpleNamespace

import pytest
import pytest_asyncio
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from transcriber.corrections import split_segment
from transcriber.database import Database
from transcriber.deps import authenticate, get_transcriber_db_from_request
from transcriber.export.segments import build_segment_list
from transcriber.export.srt_export import segments_to_srt
from transcriber.routes.corrections import router

WORDS = [{"word": w, "start": float(i), "end": i + 0.8} for i, w in enumerate(["one", "two", "three"])]


@pytest_asyncio.fixture
async def ctx(tmp_path):
    db = Database(str(tmp_path / "t.db"))
    await db.connect()
    pid = await db.create_project("P", "", "u1")
    rid = await db.create_recording(pid, "a.wav", "/tmp/a.wav", "u1")
    ada = await db.create_speaker(rid, "SPEAKER_00", "Ada", None)
    ben = await db.create_speaker(rid, "SPEAKER_01", "Ben", None)
    first = await db.create_segment(rid, ada, 0.0, 3.0, "one two three", words=WORDS)
    second = await db.create_segment(rid, ben, 3.0, 4.0, "four")
    third = await db.create_segment(rid, ben, 4.0, 5.0, "five")
    other = await db.create_recording(pid, "b.wav", "/tmp/b.wav", "u1")
    stranger = await db.create_speaker(other, "SPEAKER_00", "Cy", None)
    who = SimpleNamespace(id="u1", is_admin=False)
    app = FastAPI()

    def as_caller(request: Request) -> None:
        request.state.user = who

    async def the_db():
        return db

    app.dependency_overrides[authenticate] = as_caller
    app.dependency_overrides[get_transcriber_db_from_request] = the_db
    app.include_router(router, prefix="/api/transcriber")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield SimpleNamespace(
            client=client, db=db, rid=rid, who=who, ben=ben, stranger=stranger, segments=(first, second, third)
        )
    await db.close()


def _seg(segment_id, tail):
    return f"/api/transcriber/segments/{segment_id}/{tail}"


@pytest.mark.asyncio
async def test_reassign_refuses_a_speaker_of_another_recording(ctx):
    url = _seg(ctx.segments[0], "speaker")
    assert (await ctx.client.patch(url, json={"speaker_id": ctx.stranger})).status_code == 400
    moved = await ctx.client.patch(url, json={"speaker_id": ctx.ben})
    assert moved.json()["speaker_id"] == ctx.ben


@pytest.mark.asyncio
async def test_split_uses_word_times_and_keeps_notes_and_engine_text(ctx):
    await ctx.db.create_note(ctx.segments[0], ctx.rid, "keep me")
    response = await ctx.client.post(_seg(ctx.segments[0], "split"), json={"position": 4})
    first, second = response.json()
    assert (first["text"], first["end_time"], second["text"], second["start_time"]) == ("one", 0.8, "two three", 1.0)
    assert (first["original_text"], second["original_text"]) == ("one", "two three")
    assert [n["segment_id"] for n in await ctx.db.list_notes(ctx.rid)] == [ctx.segments[0]]


def test_splitting_an_edited_segment_keeps_the_whole_engine_text():
    segment = {"text": "fixed words here", "original_text": "heard wrong", "start_time": 0.0, "end_time": 2.0}
    first, second = split_segment(segment, 6)
    assert (first["original_text"], second["original_text"]) == ("heard wrong", "")
    assert first["end_time"] == second["start_time"]


@pytest.mark.asyncio
async def test_join_keeps_notes_and_refuses_non_neighbours(ctx):
    first, second, third = ctx.segments
    await ctx.db.create_note(third, ctx.rid, "on the third")
    refused = await ctx.client.post("/api/transcriber/segments/join", json={"segment_ids": [first, third]})
    assert refused.status_code == 400
    joined = await ctx.client.post("/api/transcriber/segments/join", json={"segment_ids": [second, third]})
    assert joined.json()["text"] == "four five"
    assert [n["segment_id"] for n in await ctx.db.list_notes(ctx.rid)] == [second]


@pytest.mark.asyncio
async def test_exports_show_the_corrections(ctx):
    await ctx.client.patch(_seg(ctx.segments[0], "speaker"), json={"speaker_id": ctx.ben})
    await ctx.client.post(_seg(ctx.segments[0], "split"), json={"position": 4})
    srt = segments_to_srt(await build_segment_list(ctx.rid, ctx.db), include_speaker=True)
    assert "Ben: one" in srt and "Ben: two three" in srt and "Ada" not in srt


@pytest.mark.asyncio
async def test_every_correction_route_refuses_another_user(ctx):
    ctx.who.id = "u2"
    first, second, _ = ctx.segments
    calls = [
        ctx.client.patch(_seg(first, "speaker"), json={"speaker_id": ctx.ben}),
        ctx.client.post(_seg(first, "split"), json={"position": 4}),
        ctx.client.post("/api/transcriber/segments/join", json={"segment_ids": [first, second]}),
    ]
    assert [(await call).status_code for call in calls] == [403, 403, 403]
