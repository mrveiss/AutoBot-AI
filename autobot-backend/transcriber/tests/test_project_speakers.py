# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Named speakers kept across a project's recordings (#23669)."""

import asyncio
from types import SimpleNamespace

import pytest
import pytest_asyncio
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from transcriber.database import Database
from transcriber.db_people import seed_placeholders
from transcriber.db_schema import StaleTranscript
from transcriber.deps import authenticate, get_transcriber_db_from_request
from transcriber.export.segments import build_segment_list
from transcriber.routes.people import router


async def _recording(db, project_id, owner="u1"):
    rid = await db.create_recording(project_id, "a.wav", "/tmp/a.wav", owner)
    speaker = await db.create_speaker(rid, "SPEAKER_00", "SPEAKER_00", None)
    await db.create_segment(rid, speaker, 0.0, 1.0, "hello")
    return rid, speaker


@pytest_asyncio.fixture
async def ctx(tmp_path):
    db = Database(str(tmp_path / "t.db"))
    await db.connect()
    pid = await db.create_project("P", "", "u1")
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
        yield SimpleNamespace(client=client, db=db, pid=pid, who=who)
    await db.close()


async def _add(ctx, project_id, *names):
    response = await ctx.client.post(f"/api/transcriber/projects/{project_id}/speakers", json={"names": list(names)})
    return response.json()


def _link(ctx, speaker_id, person_id, **extra):
    body = {"project_speaker_id": person_id, **extra}
    return ctx.client.put(f"/api/transcriber/speakers/{speaker_id}/link", json=body)


@pytest.mark.asyncio
async def test_a_list_is_added_in_one_step_and_renaming_updates_every_link(ctx):
    people = await _add(ctx, ctx.pid, "Ada Example", "Ben Example", "", "ada example")
    assert [p["name"] for p in people] == ["Ada Example", "Ben Example"]
    first_rid, first = await _recording(ctx.db, ctx.pid)
    second_rid, second = await _recording(ctx.db, ctx.pid)
    await _link(ctx, first, people[0]["id"])
    await _link(ctx, second, people[0]["id"])
    await ctx.client.patch(f"/api/transcriber/project-speakers/{people[0]['id']}", json={"name": "Ada New"})
    for rid in (first_rid, second_rid):
        assert [s["speaker_name"] for s in await build_segment_list(rid, ctx.db)] == ["Ada New"]


@pytest.mark.asyncio
async def test_removing_a_project_speaker_keeps_the_last_shown_name(ctx):
    people = await _add(ctx, ctx.pid, "Ada Example")
    rid, speaker = await _recording(ctx.db, ctx.pid)
    await _link(ctx, speaker, people[0]["id"])
    await ctx.client.delete(f"/api/transcriber/project-speakers/{people[0]['id']}")
    row = await ctx.db.get_speaker(speaker)
    assert (row["display_name"], row["project_speaker_id"]) == ("Ada Example", None)
    assert len(await ctx.db.list_segments(rid)) == 1


@pytest.mark.asyncio
async def test_a_blank_name_and_a_link_on_an_earlier_version_are_refused(ctx):
    person = (await _add(ctx, ctx.pid, "Ada Example"))[0]["id"]
    rid, speaker = await _recording(ctx.db, ctx.pid)
    await _link(ctx, speaker, person)
    blank = await ctx.client.patch(f"/api/transcriber/project-speakers/{person}", json={"name": "   "})
    earlier = await ctx.db.create_speaker(rid, "SPEAKER_09", "Kept Name", None, version=7)
    unlinked = await ctx.client.put(f"/api/transcriber/speakers/{earlier}/link", json={"project_speaker_id": None})
    assert (blank.status_code, unlinked.status_code) == (422, 409)
    assert (await ctx.db.get_speaker(speaker))["display_name"] == "Ada Example"
    assert (await ctx.db.get_speaker(earlier))["display_name"] == "Kept Name"


@pytest.mark.asyncio
async def test_no_link_is_changed_while_a_run_is_queued(ctx):
    person = (await _add(ctx, ctx.pid, "Ada Example"))[0]["id"]
    rid, speaker = await _recording(ctx.db, ctx.pid)
    await ctx.db.update_recording_status(rid, "pending")
    await ctx.db.update_recording_fields(rid, run_requested_at=1.0)
    refused = await _link(ctx, speaker, person)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "already_running"


@pytest.mark.asyncio
async def test_no_link_across_projects_or_owners(ctx):
    elsewhere = await ctx.db.create_project("Q", "", "u1")
    theirs = await ctx.db.create_project("R", "", "u2")
    await ctx.db.add_project_speakers(theirs, ["Cy Example"])
    other_person = (await ctx.db.list_project_speakers(theirs))[0]["id"]
    _, speaker = await _recording(ctx.db, ctx.pid)
    wrong_project = (await _add(ctx, elsewhere, "Ben Example"))[0]["id"]
    assert (await _link(ctx, speaker, wrong_project)).status_code == 400
    assert (await _link(ctx, speaker, other_person)).status_code == 404
    ctx.who.id = "u2"
    assert (await _link(ctx, speaker, other_person)).status_code == 403
    assert (await ctx.client.get(f"/api/transcriber/projects/{ctx.pid}/speakers")).status_code == 404


async def _seed(db, recording_id):
    async with db._write() as conn:
        await seed_placeholders(conn, recording_id)


@pytest.mark.asyncio
async def test_only_the_first_recording_gets_placeholders(ctx):
    first_rid, first = await _recording(ctx.db, ctx.pid)
    await _seed(ctx.db, first_rid)
    people = await ctx.db.list_project_speakers(ctx.pid)
    assert [(p["name"], p["is_placeholder"]) for p in people] == [("SPEAKER_00", 1)]
    second_rid, second = await _recording(ctx.db, ctx.pid)
    await _seed(ctx.db, second_rid)
    assert (await ctx.db.get_speaker(second))["project_speaker_id"] is None
    await ctx.db.name_speaker(first, "Ada Example")
    assert (await ctx.db.list_project_speakers(ctx.pid))[0]["name"] == "Ada Example"


@pytest.mark.asyncio
async def test_no_voice_profile_or_embedding_is_stored(ctx):
    cursor = await ctx.db._db().execute("PRAGMA table_info(project_speakers)")
    columns = {row["name"] for row in await cursor.fetchall()}
    assert columns == {"id", "project_id", "name", "is_placeholder", "created_at"}


@pytest.mark.asyncio
async def test_unlinking_an_unlinked_speaker_keeps_the_typed_name(ctx):
    _, speaker = await _recording(ctx.db, ctx.pid)
    await ctx.db.name_speaker(speaker, "Anna")
    assert (await _link(ctx, speaker, None)).status_code == 200
    assert (await ctx.client.put(f"/api/transcriber/speakers/{speaker}/link", json={})).status_code == 422
    assert (await ctx.db.get_speaker(speaker))["display_name"] == "Anna"


@pytest.mark.asyncio
async def test_a_suggestion_does_not_replace_a_name_typed_meanwhile(ctx):
    pid = await ctx.db.create_project("Q", "", "u1")
    rid = await ctx.db.create_recording(pid, "s.wav", "/tmp/s.wav", "u1")
    speaker = await ctx.db.create_speaker(rid, "SPEAKER_00", "SPEAKER_00", None)
    await ctx.db.add_project_speakers(pid, ["Ada Example"])
    person = (await ctx.db.list_project_speakers(pid))[0]["id"]
    await ctx.db.name_speaker(speaker, "Typed")
    with pytest.raises(StaleTranscript) as refused:
        await ctx.db.link_speaker(speaker, person, only_unnamed=True)
    assert refused.value.code == "already_named"
    assert (await ctx.db.get_speaker(speaker))["display_name"] == "Typed"


@pytest.mark.asyncio
async def test_names_added_at_once_are_listed_once_and_a_hidden_draft_does_not_stop_the_first_placeholders(ctx):
    pid = await ctx.db.create_project("Q", "", "u1")
    await asyncio.gather(*(ctx.db.add_project_speakers(pid, ["Ada Example"]) for _ in range(4)))
    assert [p["name"] for p in await ctx.db.list_project_speakers(pid)] == ["Ada Example"]

    fresh = await ctx.db.create_project("R", "", "u1")
    drafted, shown = [await ctx.db.create_recording(fresh, f"{n}.wav", f"/tmp/{n}.wav", "u1") for n in "ab"]
    hidden = await ctx.db.create_speaker(drafted, "SPEAKER_00", "SPEAKER_00", None, version=2)
    await ctx.db.create_segment(drafted, hidden, 0.0, 1.0, "draft", version=2)
    await ctx.db.create_speaker(shown, "SPEAKER_00", "SPEAKER_00", None)
    await _seed(ctx.db, shown)
    assert len(await ctx.db.list_project_speakers(fresh)) == 1


def _then_removed(monkeypatch, db, method, remove):
    """*remove* runs right after *db*.*method* returns, as another request could."""
    original = getattr(db, method)

    async def and_then(*args, **kwargs):
        result = await original(*args, **kwargs)
        await remove()
        return result

    monkeypatch.setattr(db, method, and_then)


@pytest.mark.asyncio
async def test_linking_to_a_project_speaker_removed_meanwhile_is_refused(ctx, monkeypatch):
    person = (await _add(ctx, ctx.pid, "Ada Example"))[0]["id"]
    _, speaker = await _recording(ctx.db, ctx.pid)
    _then_removed(monkeypatch, ctx.db, "get_project_speaker", lambda: ctx.db.remove_project_speaker(person))
    assert (await _link(ctx, speaker, person)).status_code == 404
    assert (await ctx.db.get_speaker(speaker))["display_name"] == "SPEAKER_00"


@pytest.mark.asyncio
async def test_a_project_speaker_removed_right_after_a_rename_is_answered_as_gone(ctx, monkeypatch):
    person = (await _add(ctx, ctx.pid, "Ada Example"))[0]["id"]
    _then_removed(monkeypatch, ctx.db, "rename_project_speaker", lambda: ctx.db.remove_project_speaker(person))
    renamed = await ctx.client.patch(f"/api/transcriber/project-speakers/{person}", json={"name": "Ada New"})
    assert renamed.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("linking", [True, False])
async def test_a_speaker_merged_away_right_after_its_link_changed_is_answered_as_gone(ctx, monkeypatch, linking):
    person = (await _add(ctx, ctx.pid, "Ada Example"))[0]["id"]
    rid, speaker = await _recording(ctx.db, ctx.pid)
    other = await ctx.db.create_speaker(rid, "SPEAKER_01", "SPEAKER_01", None)
    method = "link_speaker" if linking else "unlink_speaker"
    _then_removed(monkeypatch, ctx.db, method, lambda: ctx.db.merge_speakers(speaker, other))
    assert (await _link(ctx, speaker, person if linking else None)).status_code == 404


@pytest.mark.asyncio
async def test_a_name_another_speaker_of_the_project_has_is_refused_on_a_rename(ctx):
    ada, ben = await _add(ctx, ctx.pid, "Ada Example", "Ben Example")
    url = f"/api/transcriber/project-speakers/{ben['id']}"
    taken = await ctx.client.patch(url, json={"name": "ada example"})
    assert (taken.status_code, taken.json()["detail"]["code"]) == (409, "name_taken")
    assert (await ctx.client.patch(url, json={"name": "BEN Example"})).json()["name"] == "BEN Example"  # its own

    other = await ctx.db.create_project("Q", "", "u1")
    rid, speaker = await _recording(ctx.db, other)
    await _seed(ctx.db, rid)
    await _add(ctx, other, "Ada Example")  # the name in another project does not count; the one in this does
    with pytest.raises(StaleTranscript) as refused:
        await ctx.db.name_speaker(speaker, "Ada Example")
    assert refused.value.code == "name_taken"
    assert (await ctx.db.get_speaker(speaker))["display_name"] == "SPEAKER_00"
