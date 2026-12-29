# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One handoff of an upload at a time, recorded by the attempt that owns it, for one person (#24053)."""

from __future__ import annotations

import asyncio
import hashlib
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import fastapi
import pytest
from fastapi.testclient import TestClient

from api import knowledge as mod
from api import knowledge_chunked_upload as route
from auth_middleware import check_admin_permission
from autobot_shared.eventually import eventually
from knowledge.upload_rejections import UploadRejection
from services import chunked_upload as uploads

_DATA = b"sound" * 100
#: A transcript upload is judged by its content (#17993), so it has to start like the MP4 its name says.
_MEDIA = b"\x00\x00\x00\x20ftypisom" + _DATA
ALICE = {"user_id": "alice", "role": "admin"}


@pytest.fixture(autouse=True)
def _staging(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_UPLOAD_STAGING_DIR", str(tmp_path))


async def _uploaded(filename: str = "talk.mp4", **params) -> uploads.UploadSession:
    params = {"target": "transcript", **params}
    data = _MEDIA if params["target"] == "transcript" else _DATA

    async def body():
        yield data

    session = uploads.create_session("alice", filename, len(data), uploads.MAX_TOTAL_BYTES, params)
    return await uploads.write_chunk(session, 0, body(), hashlib.sha256(data).hexdigest())


def _stored(session: uploads.UploadSession) -> uploads.UploadSession:
    return uploads.get_upload_session(session.id, "alice")


def _started_long_ago(session: uploads.UploadSession) -> None:
    session.handoff_started_at -= 2 * uploads.SESSION_TTL_S
    uploads._save(session)


@pytest.mark.asyncio
async def test_a_result_is_recorded_only_by_the_attempt_that_owns_the_upload() -> None:
    first = await uploads.begin_handoff(await _uploaded())
    _started_long_ago(first)
    second = await uploads.begin_handoff(first)

    assert uploads.record_handoff_failure(first, "late") is False
    assert uploads.renew_handoff(first) is False
    assert _stored(second).state == "handing_off"
    assert uploads.record_handoff(second, {"document_id": "d"}) is True
    assert uploads.record_handoff_failure(first, "later") is False
    assert (_stored(second).state, _stored(second).result) == ("done", {"document_id": "d"})


@pytest.mark.asyncio
async def test_a_result_for_a_removed_upload_is_dropped() -> None:
    session = await uploads.begin_handoff(await _uploaded())
    _started_long_ago(session)
    uploads.cancel_session(session)
    assert uploads.record_handoff(session, {}) is False


@pytest.mark.asyncio
async def test_a_result_waits_for_a_request_that_holds_the_session() -> None:
    session = await uploads.begin_handoff(await _uploaded())
    with uploads._Locked(session.id):
        recording = asyncio.create_task(asyncio.to_thread(uploads.record_handoff, session, {}))
        # fixed sleep on purpose (#16255): nothing may be recorded while the lock is held; a waiting thread is silent
        await asyncio.sleep(0.05)
        assert not recording.done()
    assert await recording is True


@pytest.mark.asyncio
async def test_a_handoff_that_still_runs_is_not_started_again(monkeypatch) -> None:
    session = await uploads.begin_handoff(await _uploaded())
    monkeypatch.setattr(uploads, "SESSION_TTL_S", 4)  # renewed every second
    session.handoff_started_at -= 3
    uploads._save(session)
    started, finish = session.handoff_started_at, asyncio.Event()

    async def transcribe(*_args) -> dict:
        await finish.wait()
        return {"document_id": "d"}

    with patch.object(route, "_hand_to_transcript", transcribe):
        running = asyncio.create_task(route._hand_over(None, None, session, ALICE))
        await eventually(lambda: _stored(session).handoff_started_at > started, watch=running)
        with pytest.raises(uploads.UploadRejected):
            await uploads.begin_handoff(session)
        finish.set()
        await running
    assert _stored(session).state == "done"


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True], ids=["done", "failed"])
async def test_the_result_is_recorded_off_the_event_loop(fails) -> None:
    session = await uploads.begin_handoff(await _uploaded())
    threads = []
    save = uploads._save

    def saving(saved):
        threads.append(threading.get_ident())
        save(saved)

    handed = AsyncMock(side_effect=RuntimeError("down")) if fails else AsyncMock(return_value={})
    with patch.object(route, "_hand_to_transcript", handed), patch.object(uploads, "_save", saving):
        await route._hand_over(None, None, session, ALICE)
    assert threads and threading.get_ident() not in threads
    assert _stored(session).state == ("failed" if fails else "done")


@pytest.mark.asyncio
async def test_the_person_is_looked_up_once_for_the_check_and_the_handoff() -> None:
    session = await _uploaded()
    app = fastapi.FastAPI()
    app.include_router(route.router)
    app.dependency_overrides[check_admin_permission] = lambda: True
    auth = MagicMock()
    auth.get_user_from_request.side_effect = [ALICE, None, None]  # the sign-in ends right after the first look
    handed = AsyncMock(return_value={"document_id": "d"})
    with (
        patch.object(route, "get_auth_middleware", return_value=auth),
        patch.object(mod, "get_or_create_knowledge_base", AsyncMock(return_value=object())),
        patch.object(route, "_hand_to_transcript", handed),
    ):
        reply = await asyncio.to_thread(TestClient(app).post, f"/uploads/{session.id}/complete")
    assert reply.status_code == 202, reply.text
    assert handed.await_args.args[-1] == ALICE
    assert auth.get_user_from_request.call_count == 1


@pytest.mark.asyncio
async def test_an_ingest_that_stops_part_way_is_audited_as_partial() -> None:
    part = {"status": "partial", "fact_id": "f1", "document_id": "f1", "chunks_stored": 2, "chunks_total": 5}
    kb = MagicMock(add_document=AsyncMock(return_value=part))
    with patch.object(mod, "audit_record", MagicMock()) as audited, pytest.raises(UploadRejection):
        await mod._store_entry_of_caller(SimpleNamespace(client=None), kb, "long talk", {}, ALICE)
    entry = audited.call_args.kwargs
    assert (entry["outcome"], entry["resource_id"], entry["user_id"]) == ("partial", "f1", "alice")


@pytest.mark.asyncio
async def test_an_ingest_that_stored_nothing_leaves_no_entry() -> None:
    kb = MagicMock(add_document=AsyncMock(return_value={"status": "error"}))
    with patch.object(mod, "audit_record", MagicMock()) as audited, pytest.raises(UploadRejection):
        await mod._store_entry_of_caller(SimpleNamespace(client=None), kb, "long talk", {}, ALICE)
    audited.assert_not_called()


_PART = {"status": "partial", "fact_id": "f1", "document_id": "f1", "chunks_stored": 2, "chunks_total": 5}


@pytest.mark.asyncio
async def test_a_document_stored_in_part_is_a_failure_that_keeps_the_file_for_another_try() -> None:
    session = await _uploaded("notes.txt", target="document", title="Notes", category="uploads", tags=[])
    session = await uploads.begin_handoff(session)
    kb = MagicMock(add_document=AsyncMock(return_value=_PART))
    req = SimpleNamespace(client=None)
    with (
        patch.object(mod, "audit_record", MagicMock()) as audited,
        patch.object(mod, "get_auth_middleware", MagicMock()) as looked_up,  # the sign-in may have ended by now
    ):
        await route._hand_over(kb, req, session, ALICE)
        failed = _stored(session)
        assert (failed.state, failed.error) == ("failed", "upload.ingest_incomplete")
        assert uploads.staged_path(session).exists()
        entry = audited.call_args.kwargs
        assert (entry["outcome"], entry["resource_id"], entry["user_id"]) == ("partial", "f1", "alice")

        kb.add_document.return_value = {"status": "success", "fact_id": "f1"}
        again = await uploads.begin_handoff(failed)
        await route._hand_over(kb, req, again, ALICE)
    assert _stored(again).state == "done" and not uploads.staged_path(again).exists()
    assert audited.call_args.kwargs["outcome"] == "success"
    looked_up.assert_not_called()


@pytest.mark.asyncio
async def test_a_part_of_a_document_sent_as_one_file_is_reported_and_audited_as_a_part() -> None:
    kb = MagicMock(add_document=AsyncMock(return_value=_PART))
    auth = MagicMock()
    auth.get_user_from_request.return_value = ALICE
    with (
        patch.object(mod, "audit_record", MagicMock()) as audited,
        patch.object(mod, "get_auth_middleware", return_value=auth),
    ):
        reply = await mod.ingest_uploaded_document(
            kb, SimpleNamespace(client=None), "notes.txt", b"long notes", "Notes", "uploads", []
        )
    assert reply.status == "partial" and audited.call_args.kwargs["outcome"] == "partial"
