# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The audio routes hand a long upload or a link over, with the user's language, and answer 202 (#23731)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, create_autospec

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import knowledge
from api.multimodal import router as multimodal_router
from api.schemas_knowledge_audio import AudioIngestRequest
from api.voice import router as voice_router
from auth_middleware import get_current_user
from security_layer import SecurityLayer
from transcriber import handover

_USER = {"user_id": "u1", "username": "owner", "role": "admin"}
_ANSWER = b'{"recording_id":7,"status":"queued"}'


@pytest.fixture
def handed_over(monkeypatch):
    upload, link = AsyncMock(return_value=7), AsyncMock(return_value=7)
    monkeypatch.setattr(handover, "queue_if_long", upload)
    monkeypatch.setattr(handover, "queue_link", link)
    monkeypatch.setattr("auth_middleware.get_current_user", AsyncMock(return_value=_USER))
    monkeypatch.setattr(knowledge, "get_or_create_knowledge_base", AsyncMock(return_value=object()))
    return SimpleNamespace(upload=upload, link=link)


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(voice_router, prefix="/api/voice")
    app.include_router(multimodal_router, prefix="/api/multimodal")
    app.dependency_overrides[get_current_user] = lambda: _USER
    security = create_autospec(SecurityLayer, instance=True, spec_set=True)
    security.check_permission.return_value = True
    app.state.security_layer = security
    return TestClient(app, raise_server_exceptions=True)


def _upload(path: str, field: str, data: dict):
    return _client().post(path, files={field: ("talk.wav", b"RIFF\x00\x00\x00\x00WAVE", "audio/wav")}, data=data)


def test_voice_answers_202_and_passes_the_language_on(handed_over):
    response = _upload("/api/voice/transcribe", "audio", {"language": "lv"})
    assert (response.status_code, response.content) == (202, _ANSWER)
    assert handed_over.upload.await_args.kwargs["language"] == "lv"


def test_multimodal_answers_202(handed_over):
    response = _upload("/api/multimodal/process/audio", "file", {})
    assert (response.status_code, response.content) == (202, _ANSWER)


@pytest.mark.asyncio
async def test_a_knowledge_upload_is_handed_over_with_its_entry_and_language(handed_over):
    form = {
        "file": SimpleNamespace(filename="talk.wav", read=AsyncMock(return_value=b"RIFF\x00\x00\x00\x00WAVE")),
        "title": "Talk",
        "category": "audio",
        "tags": '["a"]',
        "language": "lv",
    }
    request = SimpleNamespace(app=object(), form=AsyncMock(return_value=form))

    answer = await knowledge.upload_audio_file(admin_check=True, req=request)

    assert (answer.status_code, answer.body) == (202, _ANSWER)
    _request, _user, data, filename, entry, language = handed_over.upload.await_args.args
    assert (data, filename, language) == (b"RIFF\x00\x00\x00\x00WAVE", "talk.wav", "lv")
    assert (entry.title, entry.category, entry.tags) == ("Talk", "audio", ["a"])


@pytest.mark.asyncio
async def test_a_knowledge_link_is_handed_over_with_its_entry_and_language(handed_over):
    body = AudioIngestRequest(url="https://media.example.com/a.mp3", title="Talk", tags=["a"], language="lv")

    answer = await knowledge.ingest_audio_url(body, admin_check=True, req=SimpleNamespace(app=object()))

    assert (answer.status_code, answer.body) == (202, _ANSWER)
    _request, _user, url, entry, language = handed_over.link.await_args.args
    assert (url, entry.title, entry.tags, language) == (body.url, "Talk", ["a"], "lv")
