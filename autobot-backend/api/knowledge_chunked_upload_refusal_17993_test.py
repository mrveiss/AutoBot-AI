# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A complete chunked upload is judged once, by the attempt that owns its handoff (#17993).

Over the real routes and the real staging store.
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import fastapi
import pytest
from fastapi.testclient import TestClient

from api import knowledge_chunked_upload as route
from auth_middleware import check_admin_permission
from media.audio import container
from services import chunked_upload as uploads

_URL = "/api/knowledge_base/uploads"
_MP4 = b"\x00\x00\x00\x20ftypisom" + bytes(64)
_NOT_MEDIA = b"MZ\x90\x00" + bytes(64)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_UPLOAD_STAGING_DIR", str(tmp_path))
    app = fastapi.FastAPI()
    app.include_router(route.router, prefix="/api/knowledge_base")
    app.dependency_overrides[check_admin_permission] = lambda: True
    auth = MagicMock(get_user_from_request=lambda request: {"user_id": "alice"})
    ingest = AsyncMock(return_value=SimpleNamespace(document_id="d", word_count=1, no_speech=None))
    with (
        patch.object(route, "get_auth_middleware", return_value=auth),
        patch("api.knowledge.get_or_create_knowledge_base", AsyncMock(return_value=object())),
        patch("api.knowledge._ingest_audio_source", ingest),
    ):
        yield TestClient(app)


def _uploaded(client: TestClient, content: bytes) -> str:
    body = {"filename": "talk.mp4", "total_size": len(content), "target": "transcript"}
    upload_id = client.post(_URL, json=body).json()["upload_id"]
    headers = {"Content-Type": "application/octet-stream"}
    reply = client.put(f"{_URL}/{upload_id}/chunks", params={"offset": 0}, content=content, headers=headers)
    assert reply.status_code == 200, reply.text
    return upload_id


def test_a_second_completion_leaves_the_finished_upload_and_its_result(client):
    upload_id = _uploaded(client, _MP4)
    assert client.post(f"{_URL}/{upload_id}/complete").status_code == 202
    assert client.post(f"{_URL}/{upload_id}/complete").status_code == 409
    final = client.get(f"{_URL}/{upload_id}").json()
    assert final["state"] == "done" and final["result"]["document_id"] == "d"


def test_a_completion_while_another_request_holds_the_upload_judges_and_removes_nothing(client):
    upload_id = _uploaded(client, _NOT_MEDIA)  # as when the last chunk is still being written
    with uploads._Locked(upload_id):
        assert client.post(f"{_URL}/{upload_id}/complete").status_code == 409
    assert client.get(f"{_URL}/{upload_id}").json()["state"] == "receiving"
    reply = client.post(f"{_URL}/{upload_id}/complete")
    assert reply.status_code == 415 and reply.json()["detail"]["claimed"] == "MP4"
    assert client.get(f"{_URL}/{upload_id}").status_code == 404


def _abandoned(upload_id: str) -> uploads.UploadSession:
    """A session whose worker went away in the middle of the handoff."""
    session = uploads._load(upload_id)
    session.state, session.handoff_started_at = "handing_off", time.time() - uploads.SESSION_TTL_S - 1
    uploads._save(session)
    return session


@pytest.mark.parametrize(("content", "status"), [(_MP4, 202), (_NOT_MEDIA, 415)])
def test_a_lost_handoff_is_judged_again_before_anything_is_handed_on(client, content, status):
    upload_id = _uploaded(client, content)
    _abandoned(upload_id)
    assert client.post(f"{_URL}/{upload_id}/complete").status_code == status


def test_only_the_attempt_that_owns_the_handoff_can_remove_it(client):
    upload_id = _uploaded(client, _NOT_MEDIA)
    stale = _abandoned(upload_id)
    newer = uploads._load(upload_id)
    newer.handoff_started_at = time.time()
    uploads._save(newer)
    uploads.discard_refused(stale)
    assert uploads._load(upload_id).state == "handing_off"
    uploads.discard_refused(newer)
    assert client.get(f"{_URL}/{upload_id}").status_code == 404


def test_a_file_that_cannot_be_read_is_kept_and_answered_503(client):
    upload_id = _uploaded(client, _MP4)
    with patch.object(container, "identify_file", side_effect=OSError("input/output error")):
        assert client.post(f"{_URL}/{upload_id}/complete").status_code == 503
    assert client.get(f"{_URL}/{upload_id}").json()["state"] == "failed"
    assert client.post(f"{_URL}/{upload_id}/complete").status_code == 202
