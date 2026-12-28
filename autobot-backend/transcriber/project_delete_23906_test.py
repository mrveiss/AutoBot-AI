# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#23906: deleting a project removes its recordings' audio, and a file that stays is logged and listed."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from fastapi import HTTPException

from services.transcriber_store_transfer import _rewrite_prefix
from tasks import transcriber_tasks
from transcriber import handover_run
from transcriber.database import Database, _note_files
from transcriber.routes import projects, recordings

_WAV = b"RIFF\x00\x00\x00\x00WAVEfmt "


@pytest_asyncio.fixture
async def store(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_MEDIA_DISK_RESERVE_BYTES", "0")
    monkeypatch.setenv("AUTOBOT_MEDIA_WORK_DIR", str(tmp_path / "work"))
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr("transcriber.upload_security.get_upload_base_dir", lambda: uploads)
    db = Database(str(tmp_path / "t.db"))
    await db.connect()
    project_id = await db.create_project("P", "", "u1")
    state = SimpleNamespace(transcriber_db=db, transcriber_upload_dir=str(uploads))
    user = SimpleNamespace(id="u1", is_admin=False)
    request = SimpleNamespace(app=SimpleNamespace(state=state), state=SimpleNamespace(user=user))
    yield SimpleNamespace(db=db, request=request, uploads=uploads, project_id=project_id)
    await db.close()


def _write(path: Path) -> None:
    path.write_bytes(_WAV)


def _contents(folder: Path) -> list[bytes]:
    return [path.read_bytes() for path in folder.iterdir()]


async def _recording(store, name: str) -> Path:
    path = store.uploads / name
    _write(path)
    await store.db.create_recording(store.project_id, name, str(path), "u1")
    return path


async def _left_behind(db: Database, path: str) -> None:
    """List *path* as an earlier delete of recording 7 that could not remove it did."""
    async with db._write() as conn:
        await _note_files(conn, [(7, path)])


async def _delete(store) -> None:
    await projects.delete_project(store.project_id, store.request, store.db)


@pytest.mark.asyncio
async def test_deleting_a_project_removes_the_audio_of_every_recording(store):
    first, second = await _recording(store, "a.wav"), await _recording(store, "b.wav")
    _write(handover_run.part_path(second))
    rows = await store.db.list_recordings(store.project_id)
    assert await store.db.claim_run(rows[0]["id"], 1.0) is not None  # one is being transcribed
    await _delete(store)
    assert not first.exists() and list(store.uploads.iterdir()) == []
    assert await store.db.files_to_remove() == []


@pytest.mark.asyncio
async def test_an_upload_that_ends_after_the_project_is_gone_leaves_no_file(store):
    insert = store.db.create_recording

    async def the_project_goes_first(*args, **kwargs):
        await _delete(store)
        return await insert(*args, **kwargs)

    upload = SimpleNamespace(filename="talk.wav", read=AsyncMock(side_effect=[_WAV, b""]))
    with patch.object(store.db, "create_recording", the_project_goes_first):
        with pytest.raises(HTTPException) as refused:
            await recordings.upload_recording(
                store.project_id, store.request, file=upload, db=store.db, expected_speakers=None
            )
    assert refused.value.status_code == 404 and list(store.uploads.iterdir()) == []


@pytest.mark.asyncio
async def test_a_fetch_that_ends_after_the_project_is_gone_leaves_no_file(store):
    path = store.uploads / f"{'a' * 32}.link"
    note = '{"url": "https://media.example.com/a.mp3"}'
    recording_id = await store.db.create_recording(store.project_id, "a", str(path), "u1", handover=note)

    async def download(_url, dest_dir):
        _write(Path(dest_dir) / "a.mp3")
        return f"{dest_dir}/a.mp3", {}

    async def installed_after_the_delete(write):
        await _delete(store)
        return write()

    recording = await store.db.get_recording(recording_id)
    with patch("knowledge.connectors.audio_connector.download_source", download):
        with patch.object(handover_run, "write_file", installed_after_the_delete):
            with pytest.raises(handover_run.RecordingDeleted):
                await handover_run.fetch_source(store.db, recording)
    assert list(store.uploads.iterdir()) == [] and await store.db.files_to_remove() == []


@pytest.mark.asyncio
async def test_a_file_that_cannot_be_removed_is_logged_and_stays_listed(store):
    stuck, other = await _recording(store, "stuck.wav"), await _recording(store, "other.wav")
    unlink = Path.unlink

    def refuse(path, *args, **kwargs):
        if path == stuck:
            raise PermissionError("read-only")
        unlink(path, *args, **kwargs)

    with patch.object(Path, "unlink", refuse), patch.object(handover_run.logger, "warning") as logged:
        await _delete(store)
    assert stuck.exists() and not other.exists()
    assert [path for _, path in await store.db.files_to_remove()] == [str(stuck)]
    assert str(stuck) not in str(logged.call_args_list) and "PermissionError" in logged.call_args.args


@pytest.mark.asyncio
async def test_deleting_one_recording_lists_its_file_the_same_way(store):
    path = await _recording(store, "one.wav")
    recording_id = (await store.db.list_recordings(store.project_id))[0]["id"]
    with patch.object(Path, "unlink", side_effect=PermissionError("read-only")):
        await recordings.delete_recording(recording_id, store.request, store.db)
    assert await store.db.files_to_remove() == [(recording_id, str(path))]


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["at_startup", "at_the_next_delete"])
async def test_a_listed_file_is_removed_when_it_is_tried_again(store, when):
    stuck = store.uploads / "stuck.wav"
    _write(stuck)
    await _left_behind(store.db, str(stuck))
    if when == "at_startup":
        await handover_run.remove_audio(store.db, [])
    else:
        await _recording(store, "next.wav")
        await _delete(store)
    assert not stuck.exists() and await store.db.files_to_remove() == []


@pytest.mark.asyncio
async def test_a_listed_file_that_a_recording_names_is_kept(store):
    live = await _recording(store, "live.wav")
    await _left_behind(store.db, str(live))
    await handover_run.remove_audio(store.db, [])
    assert live.exists() and await store.db.files_to_remove() == [(7, str(live))]


@pytest.mark.asyncio
async def test_a_listed_file_outside_the_media_directory_is_refused(store):
    outside = store.uploads.parent / "elsewhere.wav"
    _write(outside)
    await _left_behind(store.db, str(outside))
    with patch.object(handover_run.logger, "warning") as logged:
        await handover_run.remove_audio(store.db, [])
    assert outside.exists() and await store.db.files_to_remove() == [(7, str(outside))]
    assert 7 in logged.call_args.args and str(outside) not in str(logged.call_args_list)


@pytest.mark.asyncio
async def test_a_file_being_moved_in_stays_listed_through_a_delete(store):
    note = '{"url": "https://media.example.com/a.mp3"}'
    link = store.uploads / f"{'b' * 32}.link"
    recording_id = await store.db.create_recording(store.project_id, "a", str(link), "u1", handover=note)
    loop, move, listed = asyncio.get_running_loop(), handover_run._move_into_store, []

    def on_the_loop(coroutine):
        return asyncio.run_coroutine_threadsafe(coroutine, loop).result(5)

    def moving(source, dest):
        on_the_loop(recordings.delete_recording(recording_id, store.request, store.db))
        path = move(source, dest)
        listed.extend(on_the_loop(store.db.files_to_remove()))  # a worker killed here leaves this behind
        return path

    async def download(_url, dest_dir):
        _write(Path(dest_dir) / "a.mp3")
        return f"{dest_dir}/a.mp3", {}

    recording = await store.db.get_recording(recording_id)
    with patch("knowledge.connectors.audio_connector.download_source", download):
        with patch.object(handover_run, "_move_into_store", moving):
            with pytest.raises(handover_run.RecordingDeleted):
                await handover_run.fetch_source(store.db, recording)
    # stored by what the bytes say, not by the link's name (#17993)
    assert (recording_id, str(link.with_suffix(".wav"))) in listed
    assert list(store.uploads.iterdir()) == [] and await store.db.files_to_remove() == []


@pytest.mark.asyncio
async def test_a_moved_store_lists_its_files_in_the_new_place(tmp_path):
    old, new = tmp_path / "old", tmp_path / "new"
    db = Database(str(tmp_path / "copy.db"))
    await db.connect()
    await db.note_arriving_file(7, str(old / "uploads" / "a.wav"))
    await db.close()
    _rewrite_prefix(tmp_path / "copy.db", old, new)
    await db.connect()
    assert await db.files_to_remove() == [(7, str(new / "uploads" / "a.wav"))]
    await db.close()


@pytest.mark.asyncio
async def test_a_fetch_that_ends_between_the_two_checks_keeps_its_file(store):
    link, path = store.uploads / f"{'c' * 32}.link", store.uploads / f"{'c' * 32}.mp3"
    recording_id = await store.db.create_recording(store.project_id, "a", str(link), "u1")
    await store.db.note_arriving_file(recording_id, str(path))
    _write(path)  # moved in; the row does not name it yet
    checks = []

    def then_the_fetch_ends(check):
        async def checked(filepath):
            answer = await check(filepath)
            checks.append(answer)
            if len(checks) == 1:
                await store.db.update_recording_fields(recording_id, filepath=str(path))
                await store.db.forget_removed_file(str(path))
            return answer

        return checked

    names, arriving = then_the_fetch_ends(store.db.names_file), then_the_fetch_ends(store.db.file_is_arriving)
    with patch.object(store.db, "names_file", names), patch.object(store.db, "file_is_arriving", arriving):
        await handover_run.remove_audio(store.db, [])
    assert len(checks) == 2 and path.exists()


@pytest.mark.asyncio
async def test_the_worker_ends_quietly_when_the_recording_was_deleted_meanwhile(store, monkeypatch):
    process = AsyncMock(side_effect=handover_run.RecordingDeleted("deleted"))
    orchestrator = SimpleNamespace(process_recording=process)
    monkeypatch.setattr("transcriber.database.get_transcriber_db", AsyncMock(return_value=store.db))
    monkeypatch.setattr("transcriber.orchestrator.get_transcriber_orchestrator", lambda: orchestrator)
    assert await transcriber_tasks._run_pipeline(7) == {"recording_id": 7, "status": "deleted"}
    process.assert_awaited_once_with(7)


@pytest.mark.asyncio
@pytest.mark.parametrize("committed", [False, True], ids=["before the insert", "after the insert"])
async def test_an_upload_cancelled_as_its_project_is_deleted_leaves_no_file(store, committed):
    insert, reached, release, done = store.db.create_recording, asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def racing(*args, **kwargs):
        try:
            if committed:
                rid = await insert(*args, **kwargs)
            await _delete(store)
            reached.set()
            await release.wait()  # the request is cancelled while the row is not yet settled
            return rid if committed else await insert(*args, **kwargs)
        finally:
            done.set()

    upload = SimpleNamespace(filename="talk.wav", read=AsyncMock(side_effect=[_WAV, b""]))
    with patch.object(store.db, "create_recording", racing):
        call = recordings.upload_recording(
            store.project_id, store.request, file=upload, db=store.db, expected_speakers=None
        )
        uploading = asyncio.ensure_future(call)
        await asyncio.wait_for(reached.wait(), 5)
        uploading.cancel()
        with pytest.raises(asyncio.CancelledError):
            await uploading
        release.set()
        await asyncio.wait_for(done.wait(), 5)
    assert list(store.uploads.iterdir()) == [] and await store.db.files_to_remove() == []


@pytest.mark.asyncio
async def test_a_file_still_being_uploaded_is_not_removed_by_another_delete(store):
    seen = []

    async def read(_size):
        if not seen:
            await handover_run.remove_audio(store.db, [])
            await asyncio.to_thread(handover_run.remove_abandoned_parts, store.uploads)
            seen.extend(path.name for path in store.uploads.iterdir())
            return _WAV
        return b""

    upload = SimpleNamespace(filename="talk.wav", read=read)
    with patch.object(recordings, "enqueue_transcription", AsyncMock()):
        await recordings.upload_recording(
            store.project_id, store.request, file=upload, db=store.db, expected_speakers=None
        )
    assert len(seen) == 1 and seen[0].endswith(".part")
    assert _contents(store.uploads) == [_WAV]


@pytest.mark.asyncio
async def test_an_upload_cancelled_once_its_row_exists_is_still_queued(store):
    insert, reached, release, queued = store.db.create_recording, asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def slow_insert(*args, **kwargs):
        rid = await insert(*args, **kwargs)
        reached.set()
        await release.wait()
        return rid

    async def enqueue(_db, recording_id, _run_id):
        row = await store.db.get_recording(recording_id)
        assert row["expected_speakers"] == 3
        queued.set()

    upload = SimpleNamespace(filename="talk.wav", read=AsyncMock(side_effect=[_WAV, b""]))
    with (
        patch.object(store.db, "create_recording", slow_insert),
        patch.object(recordings, "enqueue_transcription", enqueue),
    ):
        call = recordings.upload_recording(
            store.project_id, store.request, file=upload, db=store.db, expected_speakers=3
        )
        uploading = asyncio.ensure_future(call)
        await asyncio.wait_for(reached.wait(), 5)
        uploading.cancel()
        with pytest.raises(asyncio.CancelledError):
            await uploading
        release.set()
        await asyncio.wait_for(queued.wait(), 5)
    assert _contents(store.uploads) == [_WAV]
