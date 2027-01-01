# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A transcript that goes straight into the knowledge base belongs to the person who sent the recording (#24013)."""

from __future__ import annotations

import contextlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from api import knowledge as mod
from api import knowledge_chunked_upload as chunked
from api.schemas_knowledge_audio import AudioIngestRequest
from knowledge.ownership import KnowledgeOwnership
from knowledge.write_scope import current_caller_write

ALICE = {"user_id": "alice", "role": "admin"}


@contextlib.asynccontextmanager
async def _staged(_data, _suffix):
    yield "/staged/talk.mp3"


def _request() -> SimpleNamespace:
    recording = SimpleNamespace(filename="talk.mp3", read=AsyncMock(return_value=b"\xff\xfb\x90\x00" + bytes(16)))
    return SimpleNamespace(app=None, client=None, form=AsyncMock(return_value={"file": recording}))


async def _by_link(_kb, req):
    body = AudioIngestRequest(url="https://example.invalid/talk.mp3")
    return await mod.ingest_audio_url(request=body, admin_check=True, req=req)


async def _by_upload(_kb, req):
    return await mod.upload_audio_file(admin_check=True, req=req)


async def _by_chunks(kb, req):
    params = {"title": "Talk", "category": "audio", "tags": [], "whisper_model": "", "language": None}
    session = SimpleNamespace(params=params, filename="talk.mp3")
    with (
        patch.object(chunked.uploads, "staged_path", return_value="/staged/talk.mp3"),
        patch("media.audio.container.require_file_matches"),  # the staged file is not on disk here
    ):
        user = chunked.get_auth_middleware().get_user_from_request(req)
        return await chunked._hand_to_transcript(kb, req, session, user)


def _transcription() -> AsyncMock:
    return AsyncMock(return_value=SimpleNamespace(content="the relay restarts", metadata={"title": "tmp1234.mp3"}))


PATHS = {"audio": _by_link, "audio/upload": _by_upload, "uploads": _by_chunks}


async def _send(path, user, stored: dict, transcribe: AsyncMock) -> None:
    """Send a recording by *path* as *user*, whose sign-in ends right after; what is stored goes into *stored*."""

    async def add_document(content, metadata):
        caller = current_caller_write()
        stored.update(content=content, metadata=metadata, written_by=caller and caller.user_id)
        return {"status": "success", "fact_id": "f1"}

    kb = MagicMock(add_document=add_document)
    middleware = MagicMock()
    middleware.get_user_from_request.side_effect = [user, None, None]
    connector = MagicMock()
    connector.discover_sources = AsyncMock(return_value=[SimpleNamespace(source_id="s1")])
    with (
        patch.object(mod, "get_or_create_knowledge_base", AsyncMock(return_value=kb)),
        patch.object(mod, "get_auth_middleware", return_value=middleware),
        patch.object(chunked, "get_auth_middleware", return_value=middleware),
        patch.object(mod, "queued_knowledge_link", AsyncMock(return_value=None)),
        patch.object(mod, "queued_knowledge_upload", AsyncMock(return_value=None)),
        patch.object(mod, "temp_media_file", _staged),
        patch.object(mod, "fetch_transcript", transcribe),
        patch.object(mod, "audit_record", MagicMock()),
        patch("knowledge.connectors.audio_connector.AudioConnector", return_value=connector),
    ):
        await PATHS[path](kb, _request())


@pytest.mark.asyncio
@pytest.mark.parametrize("path", PATHS)
async def test_a_transcript_is_given_to_its_sender_and_to_nobody_else(path) -> None:
    stored = {}
    await _send(path, ALICE, stored, _transcription())
    metadata = stored["metadata"]
    ownership = KnowledgeOwnership(MagicMock())

    assert stored["content"] == "the relay restarts"
    assert (metadata["owner_id"], stored["written_by"]) == ("alice", "alice")
    assert await ownership.check_access("f1", "alice", metadata) is True
    assert await ownership.check_access("f1", "bob", metadata) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("path", PATHS)
async def test_nothing_is_transcribed_or_stored_for_nobody(path) -> None:
    """The person is asked for before the transcription, not after hours of it."""
    stored, transcribe = {}, _transcription()
    with pytest.raises(HTTPException) as refused:
        await _send(path, None, stored, transcribe)
    assert (refused.value.status_code, stored) == (401, {})
    transcribe.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_typed_title_is_kept() -> None:
    stored = {}
    await _send("uploads", ALICE, stored, _transcription())
    assert stored["metadata"]["title"] == "Talk"


@pytest.mark.asyncio
async def test_a_transcript_stored_in_part_is_not_reported_as_stored() -> None:
    """The staged recording goes once a handoff is recorded, so a part must be recorded as a failure."""
    part = {"status": "partial", "fact_id": "f1", "document_id": "f1", "chunks_stored": 2, "chunks_total": 5}
    kb = MagicMock(add_document=AsyncMock(return_value=part))
    session = SimpleNamespace(id="u1", params={"target": "transcript"})

    async def hand_to_transcript(kb, request, _session, user):
        return {"document_id": (await mod._store_entry_of_caller(request, kb, "long talk", {}, user))["fact_id"]}

    with (
        patch.object(chunked.uploads, "verify_checksum", MagicMock()),
        patch.object(chunked.uploads, "record_handoff", MagicMock()) as done,
        patch.object(chunked.uploads, "record_handoff_failure", MagicMock()) as failed,
        patch.object(chunked, "_hand_to_transcript", hand_to_transcript),
        patch.object(mod, "audit_record", MagicMock()),
    ):
        await chunked._hand_over(kb, _request(), session, ALICE)
    done.assert_not_called()
    failed.assert_called_once_with(session, "upload.ingest_incomplete")
