# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#23906: deleting a project removes its recordings' audio, and a file that stays is logged and listed."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from fastapi import HTTPException

from transcriber import handover_run
from transcriber.database import Database
from transcriber.routes import projects, recordings


@pytest_asyncio.fixture
async def store(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_MEDIA_DISK_RESERVE_BYTES", "0")
    monkeypatch.setenv("AUTOBOT_MEDIA_WORK_DIR", str(tmp_path / "work"))
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    db = Database(str(tmp_path / "t.db"))
    await db.connect()
    project_id = await db.create_project("P", "", "u1")
    state = SimpleNamespace(transcriber_db=db, transcriber_upload_dir=str(uploads))
    user = SimpleNamespace(id="u1", is_admin=False)
    request = SimpleNamespace(app=SimpleNamespace(state=state), state=SimpleNamespace(user=user))
    yield SimpleNamespace(db=db, request=request, uploads=uploads, project_id=project_id)
    await db.close()


def _write(path: Path) -> None:
    path.write_bytes(b"audio")


async def _recording(store, name: str) -> Path:
    path = store.uploads / name
    _write(path)
    await store.db.create_recording(store.project_id, name, str(path), "u1")
    return path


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

    upload = SimpleNamespace(filename="talk.wav", read=AsyncMock(side_effect=[b"audio", b""]))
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
            with pytest.raises(FileNotFoundError):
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

    with patch.object(Path, "unlink", refuse), patch.object(handover_run.logger, "error") as logged:
        await _delete(store)
    assert stuck.exists() and not other.exists()
    assert await store.db.files_to_remove() == [str(stuck)]
    assert str(stuck) in logged.call_args.args
    await handover_run.remove_audio(store.db, await store.db.files_to_remove())  # once it can be
    assert not stuck.exists() and await store.db.files_to_remove() == []


@pytest.mark.asyncio
async def test_deleting_one_recording_lists_its_file_the_same_way(store):
    path = await _recording(store, "one.wav")
    recording_id = (await store.db.list_recordings(store.project_id))[0]["id"]
    with patch.object(Path, "unlink", side_effect=PermissionError("read-only")):
        await recordings.delete_recording(recording_id, store.request, store.db)
    assert await store.db.files_to_remove() == [str(path)]
