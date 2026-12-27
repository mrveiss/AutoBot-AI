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
from knowledge.upload_rejections import UploadRejection
from services import chunked_upload as uploads

_DATA = b"sound" * 100
ALICE = {"user_id": "alice", "role": "admin"}


@pytest.fixture(autouse=True)
def _staging(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_UPLOAD_STAGING_DIR", str(tmp_path))


async def _uploaded() -> uploads.UploadSession:
    async def body():
        yield _DATA

    params = {"target": "transcript"}
    session = uploads.create_session("alice", "talk.mp4", len(_DATA), uploads.MAX_TOTAL_BYTES, params)
    return await uploads.write_chunk(session, 0, body(), hashlib.sha256(_DATA).hexdigest())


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
        for _ in range(200):
            if _stored(session).handoff_started_at > started:
                break
            await asyncio.sleep(0.05)
        assert _stored(session).handoff_started_at > started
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
