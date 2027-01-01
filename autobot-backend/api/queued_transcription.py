# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The 202 answer of an audio route that leaves a recording to the background run (#23731).

Each function returns None when the route answers directly, as before: the recording is a clip, or this
installation has no open transcriber store to run it in. The recording is followed and read through the
transcriber's routes: ``GET /api/transcriber/recordings/{recording_id}``, ``.../progress`` and ``.../transcript``.

The transcriber is imported inside each function: its packages pull the decode and speech stacks (#17138).
"""

from fastapi import Request
from fastapi.responses import JSONResponse

from api.schemas_knowledge_audio import AudioIngestRequest
from api.schemas_queued_transcription import QUEUED_RESPONSES, TranscriptionQueuedResponse


def _answer(recording_id: int | None) -> JSONResponse | None:
    if recording_id is None:
        return None
    return JSONResponse(status_code=202, content=TranscriptionQueuedResponse(recording_id=recording_id).model_dump())


async def queued_if_long(
    request: Request, user: dict, data: bytes, filename: str | None, language: str | None = None, keep: bool = True
) -> JSONResponse | None:
    """For a route made for clips: hand a long upload over. With *keep* off it is refused, and nothing is saved."""
    from transcriber.handover import queue_if_long, refuse_if_long

    if not keep:
        await refuse_if_long(request, data)
        return None
    return _answer(await queue_if_long(request, user, data, filename or "", language=language))


async def queued_knowledge_upload(
    request: Request, data: bytes, filename: str, title: str, category: str, tags: list, language: str | None
) -> JSONResponse | None:
    """A long upload to the knowledge base: added there once it is transcribed."""
    from auth_middleware import get_current_user
    from transcriber.handover import KbEntry, queue_if_long

    user = await get_current_user(request)
    entry = KbEntry(title, category, tags)
    return _answer(await queue_if_long(request, user, data, filename, entry, language))


async def queued_knowledge_link(request: Request, ingest: AudioIngestRequest) -> JSONResponse | None:
    """A link to the knowledge base. Its length is unknown until fetched, so the background run fetches it."""
    from auth_middleware import get_current_user
    from transcriber.handover import KbEntry, queue_link

    user = await get_current_user(request)
    entry = KbEntry(ingest.title, ingest.category, ingest.tags)
    return _answer(await queue_link(request, user, ingest.url, entry, ingest.language))


__all__ = [
    "QUEUED_RESPONSES",
    "queued_if_long",
    "queued_knowledge_link",
    "queued_knowledge_upload",
]
