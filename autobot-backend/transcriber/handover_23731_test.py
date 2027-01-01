# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A long upload or a link becomes a transcriber recording and is followed there (#23731)."""

import asyncio
import errno
import os
import sqlite3
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiosqlite
import pytest
import pytest_asyncio
from fastapi import HTTPException

from api.queued_transcription import queued_if_long
from knowledge.ownership import KnowledgeOwnership
from knowledge.write_scope import CallerWrite, current_caller_write
from media.audio import work_dir
from tasks import transcriber_tasks
from transcriber import handover, handover_run
from transcriber.database import Database
from transcriber.deps import can_access_transcriber_row
from transcriber.draft import Draft, DraftSegment, SeparationResult
from transcriber.models import KbPushRequest
from transcriber.orchestrator import TranscriberOrchestrator
from transcriber.routes import kb as kb_routes
from voice_processing.providers import SpeechProvider, SpeechProviderRegistry, TranscriptSegment

_USER = {"user_id": "u1", "username": "owner"}
_WAV = b"RIFF\x00\x00\x00\x00WAVEfmt " + b"\x00" * 32
_KB = handover.KbEntry("Talk", "audio", ["a"])
_TASK = "tasks.transcriber_tasks.transcribe_recording"


@pytest_asyncio.fixture
async def store(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_MEDIA_DISK_RESERVE_BYTES", "0")
    db = Database(str(tmp_path / "t.db"))
    await db.connect()
    state = SimpleNamespace(transcriber_db=db, transcriber_upload_dir=str(tmp_path))
    yield db, SimpleNamespace(app=SimpleNamespace(state=state))
    await db.close()


@pytest.fixture(autouse=True)
def account_role(monkeypatch):
    role = AsyncMock(return_value="user")
    monkeypatch.setattr(handover_run, "_current_role", role)
    return role


@pytest.fixture(autouse=True)
def broker(monkeypatch):
    monkeypatch.setattr(handover, "_broker_reachable", lambda: True)


@pytest.fixture
def long(monkeypatch):
    monkeypatch.setattr(handover, "is_long_upload", AsyncMock(return_value=True))


async def _finished(db, recording_id, text="said"):
    orchestrator = TranscriberOrchestrator.__new__(TranscriberOrchestrator)
    orchestrator.db = db
    run_id = await db.claim_run(recording_id, 1.0)
    rows = [DraftSegment("SPEAKER_00", 0.0, 1.0, text)] if text else []
    assert await orchestrator._publish(recording_id, run_id, Draft(rows, SeparationResult(None)), [], "en", 0.0)


@pytest.mark.asyncio
async def test_a_long_upload_is_answered_202_and_belongs_to_its_uploader(store, long):
    db, request = store
    with patch(_TASK) as task:
        answer = await queued_if_long(request, _USER, _WAV, "talk.wav")
    assert answer.status_code == 202
    (project,) = await db.list_projects("u1")
    (recording,) = await db.list_recordings(project["id"])
    assert answer.body == b'{"recording_id":%d,"status":"queued"}' % recording["id"]
    assert (project["name"], recording["filename"]) == (handover.HANDOVER_PROJECT, "talk.wav")
    assert can_access_transcriber_row(recording, "u1") and not can_access_transcriber_row(recording, "u2")
    task.delay.assert_called_once_with(recording["id"])
    with open(recording["filepath"], "rb") as fh:
        assert fh.read() == _WAV


@pytest.mark.asyncio
async def test_a_second_long_upload_joins_the_same_project(store, long):
    db, request = store
    with patch(_TASK):
        await handover.queue_if_long(request, _USER, _WAV, "a.wav")
        await handover.queue_if_long(request, _USER, _WAV, "b.wav")
    assert len(await db.list_projects("u1")) == 1


@pytest.mark.asyncio
async def test_a_clip_and_an_installation_without_the_store_are_answered_directly(store, monkeypatch):
    db, request = store
    monkeypatch.setattr(handover, "is_long_upload", AsyncMock(return_value=False))
    assert await queued_if_long(request, _USER, _WAV, "a.wav") is None
    without = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    assert await queued_if_long(without, _USER, _WAV, "a.wav") is None
    assert await db.list_projects("u1") == []


@pytest.mark.asyncio
async def test_a_long_upload_that_must_not_be_kept_is_refused_and_nothing_is_saved(store, long, tmp_path):
    db, request = store
    with pytest.raises(HTTPException) as refused:
        await queued_if_long(request, _USER, _WAV, "a.wav", keep=False)
    assert (refused.value.status_code, refused.value.detail["code"]) == (413, handover.TOO_LONG_CODE)
    assert await db.list_projects("u1") == [] and not list(tmp_path.glob("*.wav"))


@pytest.mark.parametrize(
    ("head", "name", "suffix"),
    [
        (_WAV[:16], "a.mp3", ".wav"),
        (b"\x00\x00\x00\x20ftypisom", "a.mp4", ".mp4"),
        (b"\x1a\x45\xdf\xa3", "talk.mkv", ".mkv"),
        (b"OggS", "blob", ".ogg"),
        (b"????", "a.flac", ".flac"),
    ],
)
def test_the_stored_suffix_follows_the_content(head, name, suffix):
    assert handover_run.stored_suffix(head, name) == suffix


@pytest.mark.asyncio
@pytest.mark.parametrize("another_volume", [False, True])
async def test_a_link_is_downloaded_where_the_cleanup_looks_and_ends_in_the_store(
    store, tmp_path, monkeypatch, another_volume
):
    db, request = store
    monkeypatch.setenv("AUTOBOT_MEDIA_WORK_DIR", str(tmp_path / "work"))
    with patch(_TASK):
        recording_id = await handover.queue_link(request, _USER, "https://media.example.com/a.mp3", _KB)
    seen = []

    async def download(link, dest_dir):
        decode_dir = os.path.dirname(dest_dir)  # the link goes into media/ of a work directory of its own
        seen.append(decode_dir)
        assert os.path.basename(dest_dir) == "media" and os.path.basename(decode_dir).startswith(work_dir._PREFIX)
        assert os.path.dirname(decode_dir) == str(tmp_path / "work")
        assert os.path.isfile(os.path.join(decode_dir, work_dir._LOCK_NAME))
        assert work_dir.remove_abandoned_work_dirs() == 0  # in use, so left alone
        with open(f"{dest_dir}/a.mp3", "wb") as fh:
            fh.write(b"\xff\xfb\x90\x00data")
        return f"{dest_dir}/a.mp3", {}

    replace = os.replace

    def across(source, target):
        if another_volume and str(target).endswith(".mp3") and not str(source).endswith(".part"):
            raise OSError(errno.EXDEV, "another volume")
        return replace(source, target)

    monkeypatch.setattr(os, "replace", across)
    with patch("knowledge.connectors.audio_connector.download_source", download):
        path = await handover_run.fetch_source(db, await db.get_recording(recording_id))
    with open(path, "rb") as fh:
        assert fh.read() == b"\xff\xfb\x90\x00data"
    assert os.path.dirname(path) == str(tmp_path) and not os.path.exists(seen[0])
    assert not [name for name in os.listdir(tmp_path) if name.endswith(".part")]


@pytest.mark.asyncio
async def test_a_link_is_queued_without_a_file_and_the_worker_fetches_it(store, tmp_path):
    db, request = store
    url = "https://media.example.com/talks/talk.mp3"
    with patch(_TASK):
        recording_id = await handover.queue_link(request, _USER, url, handover.KbEntry("", "audio", []))
    recording = await db.get_recording(recording_id)
    assert recording["filename"] == "talk.mp3" and recording["filepath"].endswith(".link")

    async def download(link, dest_dir):
        assert link == url
        with open(f"{dest_dir}/talk.mp3", "wb") as fh:
            fh.write(b"\xff\xfb\x90\x00data")
        return f"{dest_dir}/talk.mp3", {}

    with patch("knowledge.connectors.audio_connector.download_source", download):
        path = await handover_run.fetch_source(db, recording)
    assert path.endswith(".mp3") and (await db.get_recording(recording_id))["filepath"] == path
    with patch("knowledge.connectors.audio_connector.download_source", AsyncMock(side_effect=AssertionError)):
        assert await handover_run.fetch_source(db, await db.get_recording(recording_id)) == path


@pytest.mark.asyncio
async def test_the_transcript_goes_to_the_knowledge_base_once(store, long):
    db, request = store
    with patch(_TASK):
        recording_id = await handover.queue_if_long(request, _USER, _WAV, "talk.wav", _KB)
    assert await handover_run.deliver_to_kb(db, recording_id) is False  # not transcribed yet
    await _finished(db, recording_id)
    ingest = AsyncMock(return_value={"status": "success", "fact_id": "f1"})  # an ingest answers with a dict
    with patch("knowledge.get_knowledge_base", AsyncMock(return_value=MagicMock())):
        with patch("knowledge.kb_ingest_result.ingest_in_kb", ingest):
            assert await handover_run.deliver_to_kb(db, recording_id) is True
            assert await handover_run.deliver_to_kb(db, recording_id) is True
    ingest.assert_awaited_once()
    _kb, text, metadata = ingest.await_args.args
    assert (text, metadata["title"], metadata["category"], metadata["tags"]) == ("said", "Talk", "audio", ["a"])
    assert await db.get_latest_kb_push(recording_id)


@pytest.mark.asyncio
async def test_a_failed_add_leaves_the_recording_not_pushed(store, long):
    db, request = store
    with patch(_TASK):
        recording_id = await handover.queue_if_long(request, _USER, _WAV, "talk.wav", _KB)
    await _finished(db, recording_id)
    with patch("knowledge.get_knowledge_base", AsyncMock(side_effect=RuntimeError("down"))):
        assert await handover_run.deliver_to_kb(db, recording_id) is True
    assert await db.get_latest_kb_push(recording_id) is None
    recording = await db.get_recording(recording_id)
    assert (recording["status"], recording["failure_reason"]) == ("complete", handover_run.KB_FAILURE_REASON)
    ingest = AsyncMock(return_value={"status": "success", "fact_id": "f1"})
    with patch("knowledge.get_knowledge_base", AsyncMock(return_value=MagicMock())):
        with patch("knowledge.kb_ingest_result.ingest_in_kb", ingest):
            assert await handover_run.deliver_to_kb(db, recording_id) is True
    assert ingest.await_args.args[2]["tags"] == ["a"]
    assert await db.get_latest_kb_push(recording_id)
    assert (await db.get_recording(recording_id))["failure_reason"] is None


@pytest.mark.asyncio
async def test_a_task_handed_out_again_after_a_restart_adds_without_transcribing_twice(store, long):
    db, request = store
    with patch(_TASK):
        recording_id = await handover.queue_if_long(request, _USER, _WAV, "talk.wav", _KB)
    await _finished(db, recording_id)
    orchestrator = MagicMock()
    with patch("transcriber.database.get_transcriber_db", AsyncMock(return_value=db)):
        with patch("transcriber.orchestrator.get_transcriber_orchestrator", orchestrator):
            with patch.object(handover_run, "_add_to_kb", AsyncMock(return_value=None)) as add:
                result = await transcriber_tasks._run_pipeline(recording_id)
    assert result == {"recording_id": recording_id, "status": "complete"}
    add.assert_awaited_once()
    orchestrator.assert_not_called()


@pytest.mark.asyncio
async def test_a_task_handed_out_again_while_the_run_goes_on_does_not_start_a_second_one(store, long):
    """The broker hands an unacknowledged task out again after ``visibility_timeout``; a long run outlasts it."""
    db, request = store
    with patch(_TASK):
        recording_id = await handover.queue_if_long(request, _USER, _WAV, "talk.wav")
    run_id = await db.claim_run(recording_id, 1.0)
    orchestrator = TranscriberOrchestrator.__new__(TranscriberOrchestrator)
    orchestrator.db = db
    with pytest.raises(ValueError, match="not pending"):
        await orchestrator.process_recording(recording_id)
    recording = await db.get_recording(recording_id)
    assert (recording["run_id"], recording["status"]) == (run_id, "processing")


class _Engine(SpeechProvider):
    def __init__(self, external: bool) -> None:
        self.is_external = external
        self.calls = 0

    async def transcribe(self, audio_path, language=None):
        self.calls += 1
        return [TranscriptSegment("said", 0.0, 1.0, 0.9)]

    @property
    def provider_name(self):
        return "external" if self.is_external else "local"

    @property
    def supported_languages(self):
        return ["en"]


@pytest.mark.asyncio
@pytest.mark.parametrize("note", ["{}", "not json", None])
@pytest.mark.parametrize(("choice", "expected"), [("external", (1, 0)), ("local", (0, 1))])
async def test_a_handed_over_recording_is_recognised_by_what_was_chosen(note, choice, expected):
    external, local = _Engine(True), _Engine(False)
    registry = SpeechProviderRegistry()
    registry.register("en", external, priority=20)
    registry.register("en", local, priority=5)
    registry.declare_opt_in(external, lambda: choice == "external")
    registry.declare_choice(lambda: choice)  # #24187: handed over or not
    orchestrator = TranscriberOrchestrator.__new__(TranscriberOrchestrator)
    orchestrator.provider_registry = registry
    orchestrator._diarize = AsyncMock(return_value=SeparationResult("unavailable"))

    await orchestrator._build_draft({"id": 1, "handover": note}, "a.wav", "en", "en")

    assert (external.calls, local.calls) == expected
    assert orchestrator._diarize.await_count == (0 if note is not None else 1)


async def _only_recording(db):
    (project,) = await db.list_projects("u1")
    (recording,) = await db.list_recordings(project["id"])
    return recording


@pytest.mark.asyncio
async def test_the_note_and_the_language_are_written_with_the_row(store, long):
    """One write: there is no moment at which the row could be taken for a page upload."""
    db, request = store
    with patch.object(db, "update_recording_fields", AsyncMock(side_effect=AssertionError)):
        with patch(_TASK):
            await handover.queue_if_long(request, _USER, _WAV, "a.wav", _KB, "lv-LV")
    recording = await _only_recording(db)
    assert recording["requested_language"] == "lv"
    assert handover_run.handover_of(recording)["kb"]["title"] == "Talk"


@pytest.mark.asyncio
async def test_a_run_that_cannot_be_queued_is_answered_503_and_kept(store, long):
    db, request = store
    with patch(_TASK) as task:
        task.delay.side_effect = ConnectionError("broker down")
        with pytest.raises(HTTPException) as refused:
            await handover.queue_if_long(request, _USER, _WAV, "a.wav")
    recording = await _only_recording(db)
    assert refused.value.status_code == 503
    assert refused.value.detail["recording_id"] == recording["id"]
    assert recording["status"] == "error" and os.path.isfile(recording["filepath"])


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [RuntimeError("database"), asyncio.CancelledError()])
async def test_after_the_row_exists_the_file_is_never_deleted(store, long, monkeypatch, error):
    db, request = store
    monkeypatch.setattr(handover, "enqueue_transcription", AsyncMock(side_effect=error))
    with pytest.raises(type(error)):
        await handover.queue_if_long(request, _USER, _WAV, "a.wav")
    recording = await _only_recording(db)
    assert recording["status"] == "error" and os.path.isfile(recording["filepath"])


@pytest.mark.asyncio
async def test_a_link_without_a_broker_is_left_to_the_request(store, monkeypatch):
    db, request = store
    monkeypatch.setattr(handover, "_broker_reachable", lambda: False)
    assert await handover.queue_link(request, _USER, "https://media.example.com/a.mp3", _KB) is None
    assert await db.list_projects("u1") == []


@pytest.mark.asyncio
async def test_the_fetched_title_names_a_link_given_none(store):
    db, request = store
    with patch(_TASK):
        rid = await handover.queue_link(
            request, _USER, "https://media.example.com/a.mp3", handover.KbEntry("", "audio", [])
        )

    async def download(_link, dest_dir):
        with open(f"{dest_dir}/a.mp3", "wb") as fh:
            fh.write(b"\xff\xfb\x90\x00data")
        return f"{dest_dir}/a.mp3", {"title": "Budget talk"}

    with patch("knowledge.connectors.audio_connector.download_source", download):
        await handover_run.fetch_source(db, await db.get_recording(rid))
    recording = await db.get_recording(rid)
    assert recording["filename"] == "Budget talk"
    assert handover_run.handover_of(recording)["kb"]["title"] == "Budget talk"


@pytest.mark.asyncio
async def test_a_cancelled_write_leaves_no_file(tmp_path):
    entered, release, written = threading.Event(), threading.Event(), threading.Event()

    def write():
        entered.set()
        release.wait(10)
        (tmp_path / "partial").write_bytes(b"x")
        written.set()
        return str(tmp_path / "partial")

    task = asyncio.ensure_future(work_dir.write_file(write))
    assert await asyncio.to_thread(entered.wait, 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    release.set()
    assert await asyncio.to_thread(written.wait, 10)
    async with asyncio.timeout(10):  # the clean-up runs on the loop once the thread has returned
        while (tmp_path / "partial").exists():
            await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_a_failed_commit_leaves_neither_row_nor_file(store, long, monkeypatch, tmp_path):
    db, request = store
    pid = await db.create_project(handover.HANDOVER_PROJECT, "", user_id="u1")
    monkeypatch.setattr(db, "project_named", AsyncMock(return_value=pid))  # so the recording's commit is what fails
    with monkeypatch.context() as patched:
        patched.setattr(aiosqlite.Connection, "commit", AsyncMock(side_effect=sqlite3.OperationalError("busy")))
        with pytest.raises(sqlite3.OperationalError):
            await handover.queue_if_long(request, _USER, _WAV, "a.wav")
    await db._db().commit()  # a later commit must not bring the row back
    (project,) = await db.list_projects("u1")
    assert await db.list_recordings(project["id"]) == []
    assert not list(tmp_path.glob("*.wav"))


@pytest.mark.asyncio
async def test_two_cancellations_during_the_write_keep_the_file_of_the_row(store, long, monkeypatch):
    db, request = store
    entered, release = asyncio.Event(), asyncio.Event()
    create = db.create_recording

    async def slow(*args, **kwargs):
        entered.set()
        await release.wait()
        return await create(*args, **kwargs)

    monkeypatch.setattr(db, "create_recording", slow)
    call = asyncio.ensure_future(handover.queue_if_long(request, _USER, _WAV, "a.wav"))
    await asyncio.wait_for(entered.wait(), 5)
    for _ in range(2):
        call.cancel()
        await asyncio.sleep(0)
    with pytest.raises(asyncio.CancelledError):
        await call
    closing = [t for t in asyncio.all_tasks() if t.get_coro().__name__ == "_close_cancelled"]
    release.set()
    await asyncio.wait_for(asyncio.gather(*closing), 5)
    recording = await _only_recording(db)
    assert recording["status"] == "error" and os.path.isfile(recording["filepath"])


async def _transcribed_for_kb(db, request, text="said"):
    with patch(_TASK):
        recording_id = await handover.queue_if_long(request, _USER, _WAV, "talk.wav", _KB)
    await _finished(db, recording_id, text)
    return recording_id


def _caller(user_id):
    return SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=user_id, is_admin=True)))


def _kb_holding(content, **metadata):
    """A knowledge base with one fact, under the real ownership rules."""
    kb = MagicMock()
    kb.ownership_manager = KnowledgeOwnership(MagicMock())
    kb.get_fact.return_value = {"content": content, "metadata": metadata}
    return kb


async def _push(db, recording_id, user_id, ingest, stored=None):
    kb = _kb_holding(stored, owner_id=user_id)
    joined = AsyncMock(return_value={"added": 1, "already_present": 0, "missing": 0})
    with patch("knowledge.get_knowledge_base", AsyncMock(return_value=kb)):
        with (
            patch("knowledge.kb_ingest_result.ingest_in_kb", ingest),
            patch.object(kb_routes, "route_to_collection", joined),
        ):
            body = KbPushRequest(collection_id="c1")
            return await kb_routes.kb_push(recording_id, body, _caller(user_id), db)


@pytest.mark.asyncio
async def test_a_push_of_a_handed_over_recording_keeps_title_category_and_tags(store, long):
    db, request = store
    recording_id = await _transcribed_for_kb(db, request)
    ingest = AsyncMock(return_value={"status": "success", "fact_id": "f1"})
    assert (await _push(db, recording_id, "u1", ingest))["status"] == "ok"
    _kb, _text, metadata = ingest.await_args.args
    assert (metadata["title"], metadata["category"], metadata["tags"]) == ("Talk", "audio", ["a"])


@pytest.mark.asyncio
async def test_another_user_cannot_push_a_handed_over_recording(store, long):
    db, request = store
    recording_id = await _transcribed_for_kb(db, request)
    ingest = AsyncMock()
    with pytest.raises(HTTPException) as refused:
        await _push(db, recording_id, "u2", ingest)
    assert refused.value.status_code == 404
    ingest.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("stored", "status"), [("said", "ok"), ("sad", "failed")])
async def test_a_duplicate_counts_as_pushed_only_when_the_stored_text_is_this_one(store, long, stored, status):
    db, request = store
    recording_id = await _transcribed_for_kb(db, request)
    ingest = AsyncMock(return_value={"status": "duplicate", "fact_id": "f1"})
    assert (await _push(db, recording_id, "u1", ingest, stored))["status"] == status
    assert bool(await db.get_latest_kb_push(recording_id)) is (status == "ok")
    reason = (await db.get_recording(recording_id))["failure_reason"]
    assert reason == (None if status == "ok" else handover_run.KB_SIMILAR_REASON)


async def _deliver(db, recording_id, kb, ingest):
    with patch("knowledge.get_knowledge_base", AsyncMock(return_value=kb)):
        with patch("knowledge.kb_ingest_result.ingest_in_kb", ingest):
            return await handover_run.deliver_to_kb(db, recording_id)


@pytest.mark.parametrize("held", ["said", "sad"], ids=["the same text", "another text"])
@pytest.mark.asyncio
async def test_a_fact_the_owner_may_not_read_is_neither_counted_nor_named(store, long, held):
    db, request = store
    recording_id = await _transcribed_for_kb(db, request)
    ingest = AsyncMock(return_value={"status": "duplicate", "fact_id": "f1"})
    assert await _deliver(db, recording_id, _kb_holding(held, owner_id="someone-else"), ingest) is True
    ingest.assert_awaited_once()  # settled: the task is not tried again
    assert await db.get_latest_kb_push(recording_id) is None
    recording = await db.get_recording(recording_id)
    assert recording["failure_reason"] == handover_run.KB_FAILURE_REASON  # says nothing of another entry
    assert await db.claim_kb_add(recording_id, "next", 1.0, stale_before=0)


@pytest.mark.asyncio
@pytest.mark.parametrize(("owner", "reads"), [({"owner_id": "u1"}, True), ({"owner_id": "u2"}, False), ({}, False)])
async def test_an_admins_hand_over_reads_back_only_what_is_theirs(store, long, account_role, owner, reads):
    """An admin has no bypass here (#16654), so the entry they store names them as its owner."""
    db, request = store
    account_role.return_value = "admin"
    with patch(_TASK):
        recording_id = await handover.queue_if_long(request, {**_USER, "role": "admin"}, _WAV, "talk.wav", _KB)
    await _finished(db, recording_id)
    ingest = AsyncMock(return_value={"status": "duplicate", "fact_id": "f1"})
    assert await _deliver(db, recording_id, _kb_holding("said", **owner), ingest) is True
    assert ingest.await_args.args[2]["owner_id"] == "u1"
    assert bool(await db.get_latest_kb_push(recording_id)) is reads
    reason = (await db.get_recording(recording_id))["failure_reason"]
    assert reason == (None if reads else handover_run.KB_FAILURE_REASON)


@pytest.mark.asyncio
async def test_the_background_write_is_made_as_who_handed_the_recording_over(store, long):
    db, request = store
    with patch(_TASK):
        user = {**_USER, "role": "user", "org_id": "org-1"}
        recording_id = await handover.queue_if_long(request, user, _WAV, "talk.wav", _KB)
    await _finished(db, recording_id)
    seen = []

    async def ingest(_kb, _text, _metadata):
        seen.append(current_caller_write())
        return {"status": "success", "fact_id": "f1"}

    assert await _deliver(db, recording_id, MagicMock(), ingest) is True
    assert seen == [CallerWrite("u1", "org-1", "user")]


@pytest.mark.asyncio
async def test_a_user_who_is_no_admin_cannot_add_to_a_collection(store, long):
    db, request = store
    recording_id = await _transcribed_for_kb(db, request)
    caller = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id="u1", is_admin=False)))
    ingest = AsyncMock()
    with patch("knowledge.kb_ingest_result.ingest_in_kb", ingest):
        with pytest.raises(HTTPException) as refused:
            body = KbPushRequest(collection_id="somebody-elses")
            await kb_routes.kb_push(recording_id, body, caller, db)
    assert refused.value.status_code == 403
    ingest.assert_not_awaited()
