# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every way a recording comes in asks what it really is before keeping or decoding it (#17993)."""

import asyncio
import io
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException, UploadFile

from api import knowledge_chunked_upload
from api.knowledge_audio import require_audio_content
from knowledge.connectors import audio_connector
from media.audio.container import ContainerMismatchError
from media.audio.upload_limits import read_capped_audio
from transcriber import handover, upload_security, upload_store

_NOT_AUDIO = b"MZ\x90\x00" + bytes(64)
_MP3 = b"\xff\xfb\x90\x00" + bytes(16)


def _upload(data: bytes, name: str) -> UploadFile:
    return UploadFile(file=io.BytesIO(data), filename=name)


def test_the_knowledge_upload_refuses_content_that_is_not_the_named_type():
    assert require_audio_content(_MP3, "talk.mp3") == ".mp3"
    with pytest.raises(HTTPException) as caught:
        require_audio_content(_NOT_AUDIO, "talk.mp3")
    assert caught.value.status_code == 415


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["talk.mp3", "blob"])
async def test_a_route_that_reads_an_upload_whole_refuses_it(name):
    assert await read_capped_audio(_upload(_MP3, "talk.mp3")) == _MP3
    with pytest.raises(HTTPException) as caught:
        await read_capped_audio(_upload(_NOT_AUDIO, name), name_from_mime="audio/webm")
    assert caught.value.status_code == 415


@pytest.mark.asyncio
async def test_a_coded_route_gets_its_code_with_the_refusal():
    with pytest.raises(HTTPException) as caught:
        await read_capped_audio(_upload(_NOT_AUDIO, "talk.mp3"), content_code="voice.unsupported_audio")
    assert caught.value.detail["code"] == "voice.unsupported_audio"


def _session(state: str = "receiving") -> SimpleNamespace:
    size = len(_NOT_AUDIO)
    params = {"target": "transcript"}
    return SimpleNamespace(params=params, received=size, total_size=size, state=state, filename="talk.mp3")


@pytest.mark.asyncio
async def test_a_complete_chunked_upload_that_is_something_else_is_removed_and_refused(tmp_path, monkeypatch):
    staged, cancel = tmp_path / "data.mp3", MagicMock()
    await asyncio.to_thread(staged.write_bytes, _NOT_AUDIO)
    monkeypatch.setattr(knowledge_chunked_upload.uploads, "staged_path", lambda _session: staged)
    monkeypatch.setattr(knowledge_chunked_upload.uploads, "cancel_session", cancel)
    session = _session()
    with pytest.raises(HTTPException) as caught:
        await knowledge_chunked_upload._refuse_other_content(session)
    assert caught.value.status_code == 415 and caught.value.detail["claimed"] == ".mp3"
    cancel.assert_called_once_with(session)
    await knowledge_chunked_upload._refuse_other_content(_session("done"))  # already handed over: left alone
    assert cancel.call_count == 1


@pytest.mark.asyncio
async def test_the_audio_connector_refuses_a_file_before_it_is_decoded(tmp_path, monkeypatch):
    source = tmp_path / "talk.mp3"
    await asyncio.to_thread(source.write_bytes, _NOT_AUDIO)
    monkeypatch.setattr(audio_connector, "_validate_local_path", lambda _path: None)
    connector = SimpleNamespace(_run_transcription=AsyncMock())
    with pytest.raises(ContainerMismatchError):
        await audio_connector.AudioConnector._transcribe_source(connector, "id", str(source))
    connector._run_transcription.assert_not_called()


def test_a_saved_upload_is_checked_before_anything_is_written(tmp_path, monkeypatch):
    monkeypatch.setattr(upload_security, "get_user_upload_dir", lambda _user: tmp_path)
    with pytest.raises(upload_security.UploadSecurityError):
        upload_security.save_uploaded_file(_NOT_AUDIO, "talk.mp3", 1)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_a_long_upload_that_is_something_else_is_not_queued(monkeypatch):
    write = AsyncMock()
    monkeypatch.setattr(handover, "is_long_upload", AsyncMock(return_value=True))
    monkeypatch.setattr(handover, "resolve_user_id", lambda _user: 1)
    monkeypatch.setattr(handover, "write_file", write)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(transcriber_db=object())))
    with pytest.raises(HTTPException) as caught:
        await handover.queue_if_long(request, {}, _NOT_AUDIO, "talk.mp3")
    assert caught.value.status_code == 415
    write.assert_not_called()


@pytest.mark.asyncio
async def test_a_streamed_upload_that_is_refused_leaves_no_file(tmp_path):
    source, insert = io.BytesIO(_NOT_AUDIO), AsyncMock()

    async def read(size: int) -> bytes:
        return source.read(size)

    def check(_part) -> None:
        raise ContainerMismatchError("not audio", ".mp3", "")

    with pytest.raises(HTTPException) as caught:
        await upload_store.store_upload(
            read,
            tmp_path / "talk.mp3",
            insert,
            AsyncMock(),
            named=AsyncMock(),
            max_bytes=1000,
            chunk_bytes=8,
            check=check,
        )
    assert caught.value.status_code == 415 and list(tmp_path.iterdir()) == []
    insert.assert_not_called()
