# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Reassign, split and join segments (#23667)."""

import asyncio
import time
from types import SimpleNamespace

import pytest
import pytest_asyncio
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from transcriber.corrections import JOINED_TOO_LONG, MAX_SEGMENT_CHARS, join_segments, split_segment
from transcriber.database import Database
from transcriber.db_schema import StaleTranscript
from transcriber.deps import authenticate, get_transcriber_db_from_request
from transcriber.export.segments import build_segment_list
from transcriber.export.srt_export import segments_to_srt
from transcriber.routes.corrections import router
from transcriber.routes.transcripts import router as transcripts_router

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
    app.include_router(transcripts_router, prefix="/api/transcriber")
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
    response = await ctx.client.post(
        _seg(ctx.segments[0], "split"), json={"position": 4, "expected_text": "one two three"}
    )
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
async def test_a_joined_segment_can_still_be_edited(ctx):
    _, second, third = ctx.segments
    long = "x" * (MAX_SEGMENT_CHARS - len("four") - 1)  # with the space between them, exactly the limit
    await ctx.db.update_segment_text(third, long + "x", expected_text="five")
    body = {"segment_ids": [second, third]}
    refused = await ctx.client.post("/api/transcriber/segments/join", json=body)
    assert (refused.status_code, refused.json()["detail"]) == (400, JOINED_TOO_LONG)
    assert (await ctx.db.get_segment(third))["text"] == long + "x"

    await ctx.db.update_segment_text(third, long, expected_text=long + "x")
    joined = (await ctx.client.post("/api/transcriber/segments/join", json=body)).json()["text"]
    edited = {"text": "F" + joined[1:], "expected_text": joined}
    assert (await ctx.client.patch(f"/api/transcriber/segments/{second}", json=edited)).status_code == 200


@pytest.mark.asyncio
async def test_exports_show_the_corrections(ctx):
    await ctx.client.patch(_seg(ctx.segments[0], "speaker"), json={"speaker_id": ctx.ben})
    await ctx.client.post(_seg(ctx.segments[0], "split"), json={"position": 4, "expected_text": "one two three"})
    srt = segments_to_srt(await build_segment_list(ctx.rid, ctx.db), include_speaker=True)
    assert "Ben: one" in srt and "Ben: two three" in srt and "Ada" not in srt


@pytest.mark.asyncio
async def test_every_correction_route_refuses_another_user(ctx):
    ctx.who.id = "u2"
    first, second, _ = ctx.segments
    calls = [
        ctx.client.patch(_seg(first, "speaker"), json={"speaker_id": ctx.ben}),
        ctx.client.post(_seg(first, "split"), json={"position": 4, "expected_text": "one two three"}),
        ctx.client.post("/api/transcriber/segments/join", json={"segment_ids": [first, second]}),
    ]
    assert [(await call).status_code for call in calls] == [403, 403, 403]


@pytest.mark.asyncio
async def test_two_splits_of_one_row_apply_once(ctx):
    row = await ctx.db.get_segment(ctx.segments[0])
    first, second = split_segment(row, 4)
    results = await asyncio.gather(
        ctx.db.apply_split(row, first, second), ctx.db.apply_split(row, first, second), return_exceptions=True
    )
    assert sum(isinstance(r, StaleTranscript) for r in results) == 1
    assert len(await ctx.db.list_segments(ctx.rid)) == 4


@pytest.mark.asyncio
async def test_a_join_made_from_text_that_has_since_changed_is_refused(ctx):
    keep, merged = [await ctx.db.get_segment(i) for i in ctx.segments[1:]]
    await ctx.db.update_segment_text(merged["id"], "typed meanwhile", expected_text=merged["text"])
    with pytest.raises(StaleTranscript):
        await ctx.db.apply_join(keep, merged, {**keep, "text": "four five", "original_text": "four five"})
    assert [s["text"] for s in await ctx.db.list_segments(ctx.rid)][1:] == ["four", "typed meanwhile"]


@pytest.mark.asyncio
async def test_a_merge_needs_the_shown_version_and_counts_as_a_correction(ctx):
    speakers = await ctx.db.list_speakers(ctx.rid)
    earlier = await ctx.db.create_speaker(ctx.rid, "SPEAKER_09", "SPEAKER_09", None, version=7)
    with pytest.raises(StaleTranscript):
        await ctx.db.merge_speakers(earlier, speakers[0]["id"])
    await ctx.db.merge_speakers(speakers[1]["id"], speakers[0]["id"])
    assert (await ctx.db.corrections(ctx.rid))["edited_segments"] == 2


@pytest.mark.asyncio
async def test_a_row_cannot_be_corrected_while_the_recording_is_being_run_again(ctx):
    await ctx.db.update_recording_status(ctx.rid, "pending")
    assert await ctx.db.claim_run(ctx.rid, time.time()) is not None
    refused = await ctx.client.patch(_seg(ctx.segments[0], "speaker"), json={"speaker_id": ctx.ben})
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "already_running"


@pytest.mark.asyncio
async def test_a_recording_waiting_long_in_the_queue_cannot_be_corrected(ctx):
    await ctx.db.update_recording_status(ctx.rid, "pending")
    await ctx.db.update_recording_fields(ctx.rid, run_requested_at=time.time() - 10**6)
    refused = await ctx.client.patch(_seg(ctx.segments[0], "speaker"), json={"speaker_id": ctx.ben})
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "already_running"


@pytest.mark.asyncio
@pytest.mark.parametrize(("text", "spoken"), [("one too three", ["one", "too", "three"]), ("one two", None)])
async def test_word_times_follow_an_edited_text_or_are_dropped(ctx, text, spoken):
    await ctx.db.update_segment_text(ctx.segments[0], text, expected_text="one two three")
    words = (await ctx.db.get_segment(ctx.segments[0]))["words"]
    assert (words and [w["word"] for w in words]) == spoken
    assert words is None or [w["start"] for w in words] == [w["start"] for w in WORDS]


@pytest.mark.asyncio
async def test_a_run_whose_heartbeat_stopped_does_not_block_corrections(ctx):
    await ctx.db.update_recording_status(ctx.rid, "pending")
    assert await ctx.db.claim_run(ctx.rid, time.time() - 10**6) is not None

    accepted = await ctx.client.patch(_seg(ctx.segments[0], "speaker"), json={"speaker_id": ctx.ben})

    assert accepted.status_code == 200, accepted.text


@pytest.mark.asyncio
async def test_a_split_counted_in_text_that_has_changed_writes_nothing(ctx):
    before = await ctx.db.list_segments(ctx.rid)
    body = {"position": 4, "expected_text": "one two"}
    refused = await ctx.client.post(_seg(ctx.segments[0], "split"), json=body)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "changed"
    assert await ctx.db.list_segments(ctx.rid) == before


async def _every_correction(ctx):
    """One call per store method that corrects, made as if the request's own check had already passed."""
    first, second, third = [await ctx.db.get_segment(i) for i in ctx.segments]
    ada = first["speaker_id"]
    return [
        lambda: ctx.db.update_segment_text(first["id"], "typed", expected_text=first["text"]),
        lambda: ctx.db.set_segment_speaker(first["id"], ctx.ben),
        lambda: ctx.db.apply_split(first, *split_segment(first, 4)),
        lambda: ctx.db.apply_join(second, third, join_segments(second, third)),
        lambda: ctx.db.create_note(first["id"], ctx.rid, "note"),
        lambda: ctx.db.name_speaker(ada, "Anna"),
        lambda: ctx.db.merge_speakers(ada, ctx.ben),
        lambda: ctx.db.link_speaker(ada, 1),
        lambda: ctx.db.unlink_speaker(ada),
    ]


@pytest.mark.asyncio
async def test_a_run_queued_after_the_check_still_refuses_every_correction(ctx):
    note = await ctx.db.create_note(ctx.segments[0], ctx.rid, "kept")
    calls = await _every_correction(ctx)
    await ctx.db.update_recording_status(ctx.rid, "pending")
    await ctx.db.update_recording_fields(ctx.rid, run_requested_at=time.time())
    before = await ctx.db.read_transcript(ctx.rid)
    for call in [*calls, lambda: ctx.db.update_note(note, "lost"), lambda: ctx.db.delete_note(note)]:
        with pytest.raises(StaleTranscript) as refused:
            await call()
        assert refused.value.code == "already_running"
    assert await ctx.db.read_transcript(ctx.rid) == before


@pytest.mark.asyncio
async def test_a_worker_that_comes_back_cannot_publish_over_a_correction(ctx):
    await ctx.db.update_recording_status(ctx.rid, "pending")
    run_id = await ctx.db.claim_run(ctx.rid, time.time() - 10**6)
    await ctx.db.update_segment_text(ctx.segments[0], "typed", expected_text="one two three")
    assert not await ctx.db.publish_run(ctx.rid, run_id, 9, {})
    assert (await ctx.db.list_segments(ctx.rid))[0]["text"] == "typed"
    assert (await ctx.db.get_recording(ctx.rid))["failure_stage"] == "Abandoned"


@pytest.mark.asyncio
async def test_a_split_made_before_a_join_brought_in_engine_text_is_refused(ctx):
    first, second, _ = ctx.segments
    await ctx.db.update_segment_text(second, "", expected_text="four")
    row, silent = await ctx.db.get_segment(first), await ctx.db.get_segment(second)
    joined = {**join_segments(row, silent), "end_time": row["end_time"], "words": row["words"]}
    await ctx.db.apply_join(row, silent, joined)
    with pytest.raises(StaleTranscript):
        await ctx.db.apply_split(row, *split_segment(row, 4))
    assert (await ctx.db.get_segment(first))["original_text"] == "one two three four"


@pytest.mark.asyncio
async def test_two_segments_with_a_new_one_between_them_are_not_joined(ctx):
    second, third = [await ctx.db.get_segment(i) for i in ctx.segments[1:]]
    joined = join_segments(second, third)
    await ctx.db.create_segment(ctx.rid, ctx.ben, 3.5, 3.9, "said in between")
    with pytest.raises(StaleTranscript):
        await ctx.db.apply_join(second, third, joined)
    texts = [s["text"] for s in await ctx.db.list_segments(ctx.rid)]
    assert texts == ["one two three", "four", "said in between", "five"]


def _before_the_answer(monkeypatch, db, method, change):
    """Run *change* right after *db*.*method* has done its work, as another request could."""
    original = getattr(db, method)

    async def and_then(*args, **kwargs):
        result = await original(*args, **kwargs)
        monkeypatch.setattr(db, method, original)
        await change()
        return result

    monkeypatch.setattr(db, method, and_then)


async def _delete_segment(db, segment_id):
    await db._db().execute("DELETE FROM segments WHERE id=?", (segment_id,))
    await db._db().commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("asked_first", [True, False])
async def test_joining_a_segment_that_another_join_has_just_removed_is_refused(ctx, monkeypatch, asked_first):
    _, second, third = ctx.segments
    ids = [third, second] if asked_first else [second, third]
    _before_the_answer(monkeypatch, ctx.db, "get_segment", lambda: _delete_segment(ctx.db, third))
    refused = await ctx.client.post("/api/transcriber/segments/join", json={"segment_ids": ids})
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "changed"


@pytest.mark.asyncio
async def test_a_segment_removed_right_after_its_correction_is_answered_as_gone(ctx, monkeypatch):
    first = ctx.segments[0]
    _before_the_answer(monkeypatch, ctx.db, "set_segment_speaker", lambda: _delete_segment(ctx.db, first))
    gone = await ctx.client.patch(_seg(first, "speaker"), json={"speaker_id": ctx.ben})
    assert gone.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["patch", "delete"])
async def test_a_note_moved_by_a_join_during_the_request_is_still_changed(ctx, monkeypatch, method):
    _, second, third = ctx.segments
    note = await ctx.db.create_note(third, ctx.rid, "before")

    async def join_them():
        rows = [await ctx.db.get_segment(i) for i in (second, third)]
        await ctx.db.apply_join(*rows, join_segments(*rows))

    _before_the_answer(monkeypatch, ctx.db, "get_note", join_them)
    body = {"json": {"content": "after"}} if method == "patch" else {}
    answer = await ctx.client.request(method, f"/api/transcriber/notes/{note}", **body)
    assert answer.status_code == (200 if method == "patch" else 204)
    left = [(n["segment_id"], n["content"]) for n in await ctx.db.list_notes(ctx.rid)]
    assert left == ([(second, "after")] if method == "patch" else [])


@pytest.mark.asyncio
async def test_segments_of_two_recordings_are_not_joined(ctx):
    pid = (await ctx.db.get_recording(ctx.rid))["project_id"]
    other = await ctx.db.create_recording(pid, "c.wav", "/tmp/c.wav", "u1")
    elsewhere = await ctx.db.create_segment(other, None, 0.0, 1.0, "elsewhere")
    body = {"segment_ids": [ctx.segments[0], elsewhere]}
    assert (await ctx.client.post("/api/transcriber/segments/join", json=body)).status_code == 400


def _unspaced_segment(text: str, words: list | None = None) -> dict:
    return {
        "text": text,
        "original_text": text,
        "start_time": 0.0,
        "end_time": 6.0,
        "words": words,
        "is_overlap": False,
    }


@pytest.mark.parametrize("text", ["今日は良い天気です", "我们明天开会讨论预算"])
def test_text_without_spaces_splits_at_the_chosen_character_and_joins_back(text):
    first, second = split_segment(_unspaced_segment(text), 3)

    assert (first["text"], second["text"]) == (text[:3], text[3:])
    assert join_segments({**first, "is_overlap": False}, {**second, "is_overlap": False})["text"] == text


def test_text_without_spaces_takes_the_time_of_the_word_at_the_cut():
    words = [{"word": w, "start": float(i), "end": i + 0.5} for i, w in enumerate(["今日", "は", "良い"])]

    first, second = split_segment(_unspaced_segment("今日は良い", words), 3)

    assert (first["end_time"], second["start_time"]) == (1.5, 2.0)
    assert [w["word"] for w in first["words"]] == ["今日", "は"]


def _split_and_join(text, position, words=None):
    first, second = split_segment(_unspaced_segment(text, words), position)
    joined = join_segments({**first, "is_overlap": False}, {**second, "is_overlap": False})
    return first, second, joined


@pytest.mark.parametrize(
    ("text", "position"),
    [(text, at) for text in ("今日は 良い天気", "今日はAPIを使う") for at in (3, 4, 6)]
    + [("Hello 世界", 6), ("Hello 世界", 7), ("one two", 4)],
)
def test_a_split_then_a_join_gives_back_the_text_and_the_engine_text(text, position):
    _first, _second, joined = _split_and_join(text, position)

    assert (joined["text"], joined["original_text"]) == (text, text)


def test_a_cut_inside_a_timed_word_does_not_keep_that_word_whole():
    words = [{"word": w, "start": float(i), "end": i + 0.5} for i, w in enumerate(["今日は", "良い天気"])]

    first, second, _joined = _split_and_join("今日は 良い天気", 1, words)

    assert first["text"] == "今" and first["words"] is None and second["words"] is None


def test_a_second_split_keeps_the_space_the_first_one_left():
    text = "今日は 良い天気"
    segment = {"text": text, "original_text": text, "start_time": 0.0, "end_time": 4.0, "is_overlap": False}
    first, second = split_segment(segment, 4)
    head, middle = split_segment({**segment, **first}, 1)
    joined = join_segments({**segment, **head}, join_segments({**segment, **middle}, {**segment, **second}))
    assert (joined["text"], joined["original_text"]) == (text, text)
