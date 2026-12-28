# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#23731: a hand-over that goes wrong leaves nothing unreachable, stored twice or half answered."""

import asyncio
import errno
import fcntl
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from fastapi import HTTPException

from knowledge.connectors import audio_connector
from media.audio.disk_reserve import DiskReserveError
from transcriber import handover, handover_run
from transcriber.database import Database
from transcriber.draft import Draft, DraftSegment, SeparationResult
from transcriber.models import KbPushRequest
from transcriber.orchestrator import TranscriberOrchestrator
from transcriber.routes import kb as kb_routes
from transcriber.routes.recordings import delete_recording

_USER = {"user_id": "u1", "username": "owner"}
_WAV = b"RIFF\x00\x00\x00\x00WAVEfmt " + b"\x00" * 32
_KB = handover.KbEntry("Talk", "audio", ["a"])
_URL = "https://media.example.com/a.mp3"
_TASK = "tasks.transcriber_tasks.transcribe_recording"
_STORED = "0123456789abcdef0123456789abcdef.mp3"


@pytest_asyncio.fixture
async def store(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_MEDIA_DISK_RESERVE_BYTES", "0")
    monkeypatch.setenv("AUTOBOT_MEDIA_WORK_DIR", str(tmp_path / "work"))
    monkeypatch.setattr(handover, "_broker_reachable", lambda: True)
    monkeypatch.setattr(handover_run, "_current_role", AsyncMock(return_value="user"))
    monkeypatch.setattr(handover, "is_long_upload", AsyncMock(return_value=True))
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr("transcriber.upload_security.get_upload_base_dir", lambda: uploads)
    db = Database(str(tmp_path / "t.db"))
    await db.connect()
    state = SimpleNamespace(transcriber_db=db, transcriber_upload_dir=str(uploads))
    user = SimpleNamespace(id="u1", is_admin=True)
    request = SimpleNamespace(app=SimpleNamespace(state=state), state=SimpleNamespace(user=user))
    yield SimpleNamespace(db=db, request=request, uploads=uploads)
    await db.close()


def _half_written(part: Path, data: bytes = b"half") -> None:
    part.write_bytes(data)


async def _linked(store) -> int:
    with patch(_TASK):
        return await handover.queue_link(store.request, _USER, _URL, _KB)


async def _fetch(store, recording_id):
    async def download(_url, dest_dir):
        with open(f"{dest_dir}/a.mp3", "wb") as fh:
            fh.write(b"\xff\xfb\x90\x00data")
        return f"{dest_dir}/a.mp3", {}

    with patch("knowledge.connectors.audio_connector.download_source", download):
        return await handover_run.fetch_source(store.db, await store.db.get_recording(recording_id))


def _other_volume(monkeypatch):
    replace = os.replace

    def across(source, target):
        if not str(source).endswith(".part") and str(target).endswith(".mp3"):
            raise OSError(errno.EXDEV, "another volume")
        return replace(source, target)

    monkeypatch.setattr(os, "replace", across)


async def _transcribed(store) -> int:
    with patch(_TASK):
        recording_id = await handover.queue_if_long(store.request, _USER, _WAV, "talk.wav", _KB)
    orchestrator = TranscriberOrchestrator.__new__(TranscriberOrchestrator)
    orchestrator.db = store.db
    run_id = await store.db.claim_run(recording_id, 1.0)
    rows = [DraftSegment("SPEAKER_00", 0.0, 1.0, "said")]
    assert await orchestrator._publish(recording_id, run_id, Draft(rows, SeparationResult(None)), [], "en", 0.0)
    return recording_id


async def _push(store, recording_id, answer):
    kb = MagicMock()
    joined = AsyncMock(return_value={"added": 2, "already_present": 0, "missing": 0})
    with patch("knowledge.get_knowledge_base", AsyncMock(return_value=kb)):
        with patch("knowledge.kb_ingest_result.ingest_in_kb", AsyncMock(return_value=answer)):
            with patch.object(kb_routes, "route_to_collection", joined):
                body = KbPushRequest(collection_id="c1")
                return await kb_routes.kb_push(recording_id, body, store.request, store.db), joined


@pytest.mark.asyncio
async def test_every_fact_of_a_long_transcript_joins_the_collection_and_is_counted(store):
    answer = {"status": "success", "fact_id": "d", "fact_ids": ["d", "d:chunk:1"], "duplicate_chunks": []}
    body, joined = await _push(store, await _transcribed(store), answer)
    assert joined.await_args.args[2] == ["d", "d:chunk:1"]
    assert (body["status"], body["segments"], body["indexed"], body["duplicate"]) == ("ok", 2, 2, 0)


@pytest.mark.asyncio
async def test_a_partly_stored_transcript_is_counted_as_it_is(store):
    answer = {"status": "partial", "fact_id": "d", "chunks_stored": 2, "chunks_total": 5}
    body, _joined = await _push(store, await _transcribed(store), answer)
    assert (body["status"], body["segments"], body["indexed"], body["failed"]) == ("partial", 5, 2, 3)


@pytest.mark.asyncio
async def test_a_refused_owner_leaves_no_file(store):
    with pytest.raises(HTTPException) as refused:
        await handover.queue_if_long(store.request, {"username": "default"}, _WAV, "a.wav")
    assert refused.value.status_code == 403 and list(store.uploads.iterdir()) == []


@pytest.mark.asyncio
async def test_two_first_uploads_at_once_share_one_project(store, monkeypatch):
    """A lookup of its own before the insert would be caught here: both are held until both have looked."""
    listed, both = store.db.list_projects, asyncio.Event()
    looked = []

    async def look_together(*args, **kwargs):
        found = await listed(*args, **kwargs)
        looked.append(1)
        if len(looked) == 2:
            both.set()
        await asyncio.wait_for(both.wait(), 5)
        return found

    monkeypatch.setattr(store.db, "list_projects", look_together)
    with patch(_TASK):
        await asyncio.gather(*(handover.queue_if_long(store.request, _USER, _WAV, "a.wav") for _ in range(2)))
    assert len(await listed("u1")) == 1


@pytest.mark.asyncio
async def test_a_failed_hand_over_does_not_touch_a_later_run(store, monkeypatch):
    async def replaced_then_failed(db, recording_id, _run_id):
        await db._change("UPDATE recordings SET run_id=1 WHERE id=?", (recording_id,))
        raise RuntimeError("broker")

    monkeypatch.setattr(handover, "enqueue_transcription", replaced_then_failed)
    with pytest.raises(RuntimeError):
        await handover.queue_if_long(store.request, _USER, _WAV, "a.wav")
    (project,) = await store.db.list_projects("u1")
    (recording,) = await store.db.list_recordings(project["id"])
    assert recording["status"] == "pending"


@pytest.mark.asyncio
async def test_one_add_at_a_time_and_a_failed_one_gives_its_claim_back(store):
    recording_id = await _transcribed(store)
    assert await store.db.claim_kb_add(recording_id, "other", 10**10, stale_before=0)
    recording = await store.db.get_recording(recording_id)
    with patch.object(handover_run, "_add_to_kb", AsyncMock(side_effect=AssertionError("added twice"))):
        with pytest.raises(handover_run.KbAddRunning):
            await handover_run.add_handed_over(store.db, recording, "", "u1")
        with pytest.raises(HTTPException) as busy:
            await kb_routes.kb_push(recording_id, KbPushRequest(collection_id="c1"), store.request, store.db)
    assert busy.value.status_code == 409
    await store.db.release_kb_add(recording_id, "other")
    with patch.object(handover_run, "_add_to_kb", AsyncMock(side_effect=RuntimeError("down"))):
        for _ in range(2):
            with pytest.raises(RuntimeError, match="down"):
                await handover_run.add_handed_over(store.db, recording, "", "u1")


@pytest.mark.asyncio
async def test_a_claim_left_by_a_dead_process_is_taken_over(store):
    recording_id = await _transcribed(store)
    assert await store.db.claim_kb_add(recording_id, "dead", 100.0, stale_before=0)
    assert not await store.db.claim_kb_add(recording_id, "new", 200.0, stale_before=50.0)
    assert await store.db.claim_kb_add(recording_id, "new", 200.0, stale_before=150.0)


@pytest.mark.asyncio
@pytest.mark.parametrize("failing", ["row", "move"])
async def test_a_fetch_that_fails_at_the_end_can_be_run_again_and_deleted(store, monkeypatch, failing):
    recording_id = await _linked(store)
    with monkeypatch.context() as broken:
        if failing == "row":
            broken.setattr(store.db, "update_recording_fields", AsyncMock(side_effect=RuntimeError("row")))
        else:
            broken.setattr(handover_run, "_move_into_store", MagicMock(side_effect=OSError("move")))
        with pytest.raises((RuntimeError, OSError)):
            await _fetch(store, recording_id)
    assert list(store.uploads.iterdir()) == []  # nothing that no row names
    path = await _fetch(store, recording_id)
    assert os.path.isfile(path) and (await store.db.get_recording(recording_id))["filepath"] == path
    await delete_recording(recording_id, store.request, store.db)
    assert list(store.uploads.iterdir()) == []


@pytest.mark.asyncio
async def test_a_copy_to_another_volume_keeps_the_disk_reserve_there(store, monkeypatch):
    recording_id = await _linked(store)
    _other_volume(monkeypatch)
    reserve = MagicMock(side_effect=DiskReserveError())
    monkeypatch.setattr(handover_run, "require_disk_reserve", reserve)
    with pytest.raises(DiskReserveError):
        await _fetch(store, recording_id)
    reserve.assert_called_once_with(str(store.uploads), len(b"\xff\xfb\x90\x00data"))
    assert list(store.uploads.iterdir()) == []


@pytest.mark.asyncio
async def test_a_copy_left_half_done_is_overwritten_by_the_next_run(store, monkeypatch):
    recording_id = await _linked(store)
    _other_volume(monkeypatch)
    link = (await store.db.get_recording(recording_id))["filepath"]
    left = handover_run.part_path(Path(link).with_suffix(".mp3"))
    _half_written(left)
    path = await _fetch(store, recording_id)
    with open(path, "rb") as fh:
        assert fh.read() == b"\xff\xfb\x90\x00data"
    assert not left.exists()


@pytest.mark.asyncio
async def test_deleting_a_recording_removes_its_half_copy(store):
    recording_id = await _linked(store)
    path = await _fetch(store, recording_id)
    left = handover_run.part_path(Path(path))
    _half_written(left)
    await delete_recording(recording_id, store.request, store.db)
    assert list(store.uploads.iterdir()) == []


def test_at_startup_only_an_unheld_partial_copy_is_removed(tmp_path):
    left, held = tmp_path / f".{_STORED}.part", tmp_path / f".{'f' * 32}.wav.part"
    others = [tmp_path / name for name in (_STORED, "talk.mp3.part", ".notes.part", f".{'a' * 32}.txt.part")]
    for path in (left, held, *others):
        path.write_bytes(b"data")
    with open(held, "rb") as writer:
        fcntl.flock(writer, fcntl.LOCK_EX)
        assert handover_run.remove_abandoned_parts(tmp_path) == 1
    assert not left.exists() and held.exists() and all(path.exists() for path in others)


@pytest.mark.asyncio
async def test_a_run_handed_out_again_takes_over_its_own_claim(store):
    recording_id = await _transcribed(store)
    run_id = (await store.db.get_recording(recording_id))["run_id"]
    assert await store.db.claim_kb_add(recording_id, f"run:{run_id}", 10**10, stale_before=0)  # it died mid-add
    with patch.object(handover_run, "_add_to_kb", AsyncMock(return_value={"status": "success"})) as added:
        assert await handover_run.deliver_to_kb(store.db, recording_id) is True
    added.assert_awaited_once()
    assert await store.db.get_latest_kb_push(recording_id)


@pytest.mark.asyncio
async def test_a_delivery_that_finds_anothers_claim_says_the_recording_was_not_added(store):
    recording_id = await _transcribed(store)
    assert await store.db.claim_kb_add(recording_id, "other", 10**10, stale_before=0)
    with patch.object(handover_run, "_add_to_kb", AsyncMock(side_effect=AssertionError("added twice"))):
        assert await handover_run.deliver_to_kb(store.db, recording_id) is True
    recording = await store.db.get_recording(recording_id)
    assert recording["failure_reason"] == handover_run.KB_FAILURE_REASON


@pytest.mark.asyncio
async def test_releasing_or_refreshing_anothers_claim_changes_nothing(store):
    recording_id = await _transcribed(store)
    assert await store.db.claim_kb_add(recording_id, "mine", 100.0, stale_before=0)
    await store.db.release_kb_add(recording_id, "theirs")
    await store.db.refresh_kb_add(recording_id, "theirs", 900.0)
    assert not await store.db.claim_kb_add(recording_id, "theirs", 200.0, stale_before=50.0)
    assert await store.db.claim_kb_add(recording_id, "theirs", 200.0, stale_before=150.0)


@pytest.mark.asyncio
async def test_a_cancelled_add_gives_its_claim_back(store):
    recording_id = await _transcribed(store)
    recording = await store.db.get_recording(recording_id)
    entered = asyncio.Event()

    async def hang(*_args):
        entered.set()
        await asyncio.Event().wait()

    with patch.object(handover_run, "_add_to_kb", hang):
        adding = asyncio.ensure_future(handover_run.add_handed_over(store.db, recording, "", "u1"))
        await asyncio.wait_for(entered.wait(), 5)
        adding.cancel()
        with pytest.raises(asyncio.CancelledError):
            await adding
    assert await store.db.claim_kb_add(recording_id, "next", 1.0, stale_before=0)


@pytest.mark.asyncio
async def test_a_push_that_finished_before_the_claim_is_not_repeated(store, monkeypatch):
    recording_id = await _transcribed(store)
    claim = store.db.claim_kb_add

    async def another_finished_first(*args, **kwargs):
        await store.db.create_kb_push(recording_id, "", "u1")
        return await claim(*args, **kwargs)

    monkeypatch.setattr(store.db, "claim_kb_add", another_finished_first)
    with patch.object(handover_run, "_add_to_kb", AsyncMock(side_effect=AssertionError("added twice"))):
        assert await handover_run.deliver_to_kb(store.db, recording_id) is True
    assert (await store.db.get_recording(recording_id))["failure_reason"] is None


def _bytes_of(path: Path) -> bytes:
    return path.read_bytes()


@pytest.mark.parametrize("removed_while_waiting", [False, True])
def test_a_partial_file_is_emptied_only_once_it_is_locked(tmp_path, monkeypatch, removed_while_waiting):
    part = tmp_path / f".{_STORED}.part"
    part.write_bytes(b"another writer's")
    seen, lock = [], fcntl.flock

    def spy(handle, operation):
        lock(handle, operation)
        seen.append(part.read_bytes())
        if removed_while_waiting and len(seen) == 1:
            part.unlink()

    monkeypatch.setattr(handover_run.fcntl, "flock", spy)
    with handover_run._open_locked(part) as out:
        out.write(b"mine")
    assert seen[0] == b"another writer's" and _bytes_of(part) == b"mine"


class _VideoSite:
    """``yt_dlp``, writing one file where it is told to; the connector's own code picks the result."""

    def __init__(self, options):
        self.options = options

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def extract_info(self, _url, download=True):
        with open(self.options["outtmpl"] % {"id": "talk-video", "ext": "wav"}, "wb") as fh:
            fh.write(_WAV)


@pytest.mark.asyncio
async def test_a_video_link_is_stored_as_the_media_and_not_as_the_work_directory_lock(store, monkeypatch):
    monkeypatch.setitem(sys.modules, "yt_dlp", SimpleNamespace(YoutubeDL=_VideoSite))
    monkeypatch.setattr(audio_connector, "_extract_yt_metadata", lambda _url: {})
    with patch(_TASK):
        url = "https://www.youtube.com/watch?v=talk-video"
        recording_id = await handover.queue_link(store.request, _USER, url, _KB)
    path = await handover_run.fetch_source(store.db, await store.db.get_recording(recording_id))
    assert _bytes_of(Path(path)) == _WAV


def test_a_partial_copy_made_anew_while_the_cleanup_opened_the_old_one_is_left(tmp_path, monkeypatch):
    part = tmp_path / f".{_STORED}.part"
    _half_written(part)
    lock = fcntl.flock

    def replaced(handle, operation):
        lock(handle, operation)
        part.unlink()
        _half_written(part)

    monkeypatch.setattr(handover_run.fcntl, "flock", replaced)
    assert handover_run.remove_abandoned_parts(tmp_path) == 0
    assert part.exists()


@pytest.mark.asyncio
async def test_a_partly_stored_transcript_counts_what_was_there_before_as_duplicate(store):
    answer = {
        "status": "partial",
        "fact_id": "old",
        "chunks_stored": 2,
        "chunks_total": 5,
        "duplicate_chunks": [(0, "old")],
    }
    with patch.object(handover_run, "_readable_content", AsyncMock(return_value="a")):
        with patch.object(handover_run, "chunk_plain_text", return_value=["a", "b", "c", "d", "e"]):
            body, _joined = await _push(store, await _transcribed(store), answer)
    assert (body["status"], body["indexed"], body["duplicate"], body["failed"]) == ("partial", 1, 1, 3)


@pytest.mark.asyncio
async def test_the_claim_is_refreshed_while_the_add_goes_on_and_after_a_failed_refresh(store, monkeypatch):
    recording_id = await _transcribed(store)
    assert await store.db.claim_kb_add(recording_id, "mine", 100.0, stale_before=0)
    refresh, refreshed, calls = store.db.refresh_kb_add, asyncio.Event(), []

    async def fail_once(*args):
        calls.append(args)
        if len(calls) == 1:
            raise RuntimeError("the database is busy")
        await refresh(*args)
        refreshed.set()

    monkeypatch.setattr(store.db, "refresh_kb_add", fail_once)
    keeper = asyncio.ensure_future(handover_run._keep_claim(store.db, recording_id, "mine", 0))
    try:
        await asyncio.wait_for(refreshed.wait(), 5)
    finally:
        keeper.cancel()
    assert not await store.db.claim_kb_add(recording_id, "other", 200.0, stale_before=200.0)


@pytest.mark.parametrize("moment", ["downloading", "before_install", "after_install"])
@pytest.mark.asyncio
async def test_a_recording_deleted_while_its_link_is_fetched_leaves_no_file(store, monkeypatch, moment):
    recording_id = await _linked(store)
    loop, install = asyncio.get_running_loop(), handover_run._move_into_store

    async def delete():
        await delete_recording(recording_id, store.request, store.db)

    def delete_from_the_installing_thread():
        asyncio.run_coroutine_threadsafe(delete(), loop).result(5)

    def installing(source, dest):
        if moment == "before_install":
            delete_from_the_installing_thread()
        path = install(source, dest)
        if moment == "after_install":
            delete_from_the_installing_thread()
        return path

    async def download(_url, dest_dir):
        _half_written(Path(dest_dir) / "a.mp3", b"\xff\xfb\x90\x00data")  # accepted by content
        if moment == "downloading":
            await delete()
        return f"{dest_dir}/a.mp3", {}

    monkeypatch.setattr(handover_run, "_move_into_store", installing)
    recording = await store.db.get_recording(recording_id)
    with patch("knowledge.connectors.audio_connector.download_source", download):
        with pytest.raises(handover_run.RecordingDeleted):
            await handover_run.fetch_source(store.db, recording)
    assert list(store.uploads.iterdir()) == []


@pytest.mark.asyncio
async def test_a_file_that_arrives_while_the_recording_is_deleted_is_removed(store, monkeypatch):
    recording_id = await _linked(store)
    remove_row = store.db.delete_recording

    async def the_fetch_ends_first(deleted_id):
        await _fetch(store, deleted_id)  # after the route looked for a file, before the row is gone
        return await remove_row(deleted_id)

    monkeypatch.setattr(store.db, "delete_recording", the_fetch_ends_first)
    await delete_recording(recording_id, store.request, store.db)
    assert list(store.uploads.iterdir()) == []
