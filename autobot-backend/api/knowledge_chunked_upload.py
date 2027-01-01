# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Resumable knowledge uploads under /api/knowledge_base/uploads (#19713). Admin, as the single-request routes.

The handoff runs after the response, because transcribing a long video outlasts any proxy timeout; the
client polls the session. A failed handoff keeps the file, so it can be completed again. So can one whose
worker went away: a running handoff renews its session, and one not renewed for the session TTL is taken as lost.
"""

from __future__ import annotations

import asyncio
import os
from functools import partial
from typing import Callable

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Query, Request

from auth_middleware import check_admin_permission, get_auth_middleware
from autobot_shared.async_compat import finish_through_cancel
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_constants import SecurityConstants
from knowledge.schemas.chunked_upload import UploadCreate
from knowledge.upload_limit import MAX_FILE_SIZE_BYTES
from security.upload_filename_policy import require_safe_upload
from services import chunked_upload as uploads
from services.audit.taxonomy import AuditAction
from services.audit_logger import audit_log

logger = get_logger(__name__)
router = APIRouter(prefix="/uploads")

#: The one limit on a knowledge document, shared with the single-request route (#19712): extraction reads it whole.
DOCUMENT_MAX_BYTES = MAX_FILE_SIZE_BYTES


def _refusal(status: int, code: str, exc: Exception) -> HTTPException:
    """A stable code for the client to word; the message is for the log and API readers."""
    return HTTPException(status_code=status, detail={"code": code, "message": str(exc)})


def _owner(request: Request) -> str:
    return _owner_id(get_auth_middleware().get_user_from_request(request))


def _owner_id(user: dict | None) -> str:
    user = user or {}
    owner = user.get("user_id") or user.get("username")
    if not owner:
        raise HTTPException(status_code=403, detail="The upload cannot be attributed to a person")
    return str(owner)


def _session(upload_id: str, request: Request) -> uploads.UploadSession:
    return _session_of(upload_id, _owner(request))


def _session_of(upload_id: str, owner: str) -> uploads.UploadSession:
    try:
        return uploads.get_upload_session(upload_id, owner)
    except uploads.UploadSessionNotFound as exc:
        raise HTTPException(status_code=404, detail="No such upload") from exc


def _max_bytes(body: UploadCreate) -> int:
    """Judges the name for what the file is for, and returns the size that use allows."""
    if body.target == "document":
        from api.knowledge import require_safe_kb_name  # that module mounts this router

        require_safe_kb_name(body.filename)
        return DOCUMENT_MAX_BYTES
    require_safe_upload(body.filename, SecurityConstants.ALLOWED_AUDIO_EXTENSIONS)
    return uploads.MAX_TOTAL_BYTES


@router.get("/limits")
async def get_upload_limits(_admin: bool = Depends(check_admin_permission)) -> dict:
    """So the upload dialog mirrors nothing: what each use allows, and which files are media."""
    return {
        "chunk_bytes": uploads.CHUNK_BYTES,
        "document_max_bytes": min(DOCUMENT_MAX_BYTES, uploads.MAX_TOTAL_BYTES),
        "media_max_bytes": uploads.MAX_TOTAL_BYTES,
        "media_extensions": sorted(SecurityConstants.ALLOWED_AUDIO_EXTENSIONS),
    }


@router.post("")
async def create_upload(body: UploadCreate, request: Request, _admin: bool = Depends(check_admin_permission)) -> dict:
    params = body.model_dump(exclude={"filename", "total_size"})
    params["title"] = body.title or body.filename
    try:
        session = await asyncio.to_thread(
            uploads.create_session, _owner(request), body.filename, body.total_size, _max_bytes(body), params
        )
    except uploads.UploadNoSpace as exc:
        raise _refusal(507, "upload.no_space", exc) from exc
    except uploads.UploadRejected as exc:
        raise _refusal(413, "upload.too_large", exc) from exc
    return uploads.describe_upload(session)


@router.get("/expired")
async def list_expired_uploads(_admin: bool = Depends(check_admin_permission)) -> dict:
    """Abandoned sessions for a person to review; each still takes up its disk space until cancelled."""
    sessions = await asyncio.to_thread(uploads.expired_sessions)
    return {"expired": [uploads.describe_upload(session) for session in sessions]}


@router.delete("/expired/{upload_id}")
async def remove_expired_upload(
    upload_id: str, request: Request, _admin: bool = Depends(check_admin_permission)
) -> dict:
    """An admin frees an abandoned upload from the review list: a person's decision, on the record first."""
    admin = _owner(request)

    async def record(session: uploads.UploadSession) -> bool:
        return await audit_log(
            AuditAction.KNOWLEDGE_UPLOAD_SESSION_REMOVE.value,
            user_id=admin,
            ip_address=request.client.host if request.client else "unknown",
            resource=upload_id,
            details={"owner": session.owner, "filename": session.filename, "total_size": session.total_size},
            durable=True,
        )

    try:
        await uploads.remove_listed_session(upload_id, record)
    except uploads.UploadSessionNotFound as exc:
        raise HTTPException(status_code=404, detail="No such upload") from exc
    except uploads.UploadAuditFailed as exc:
        raise _refusal(503, "upload.audit_unavailable", exc) from exc
    except (uploads.UploadRejected, uploads.UploadBusy) as exc:
        raise _refusal(409, "upload.not_removable", exc) from exc
    return {"upload_id": upload_id, "removed": True}


@router.get("/{upload_id}")
async def get_upload(upload_id: str, request: Request, _admin: bool = Depends(check_admin_permission)) -> dict:
    """Where to resume from, and how the handoff went."""
    return uploads.describe_upload(_session(upload_id, request))


@router.put("/{upload_id}/chunks")
async def put_chunk(
    upload_id: str,
    request: Request,
    offset: int = Query(ge=0),
    x_chunk_sha256: str = Header(default=""),
    _admin: bool = Depends(check_admin_permission),
) -> dict:
    session = _session(upload_id, request)
    try:
        session = await uploads.write_chunk(session, offset, request.stream(), x_chunk_sha256)
    except uploads.UploadOffsetMismatch as exc:
        raise HTTPException(status_code=409, detail={"received": exc.received}) from exc
    except uploads.UploadBusy as exc:
        raise _refusal(409, "upload.busy", exc) from exc
    except uploads.UploadNoSpace as exc:
        raise _refusal(507, "upload.no_space", exc) from exc
    except uploads.UploadChunkChecksum as exc:
        raise _refusal(422, "upload.chunk_checksum", exc) from exc  # the client sends that chunk again
    except uploads.UploadRejected as exc:
        raise _refusal(422, "upload.refused", exc) from exc
    except (uploads.UploadSessionNotFound, FileNotFoundError) as exc:  # cancelled while this chunk arrived
        raise HTTPException(status_code=404, detail="No such upload") from exc
    return uploads.describe_upload(session)


def _handoff_result(reply) -> dict:
    """What the person is told about a finished upload, content that was stored already included (#24012)."""
    told = ("document_id", "word_count", "status", "chunks_total", "chunks_stored", "reused_parts")
    return {name: getattr(reply, name) for name in told}


async def _hand_to_document(kb, request: Request, session: uploads.UploadSession, user: dict | None) -> dict:
    from api.knowledge import ingest_uploaded_document

    params = session.params
    content = await asyncio.to_thread(uploads.staged_path(session).read_bytes)
    reply = await ingest_uploaded_document(
        kb,
        request,
        session.filename,
        content,
        params["title"],
        params["category"],
        params["tags"],
        user=user,
        whole=True,  # a part is a failure here: the staged file goes after a success
    )
    return _handoff_result(reply)


async def _hand_to_transcript(kb, request: Request, session: uploads.UploadSession, user: dict | None) -> dict:
    from api.knowledge import _ingest_audio_source

    params = session.params
    reply = await _ingest_audio_source(
        req=request,
        kb_to_use=kb,
        source=os.fspath(uploads.staged_path(session)),
        title=params["title"],
        category=params["category"],
        tags=params["tags"],
        whisper_model=params["whisper_model"],
        language=params["language"],
        user=user,
    )
    result = _handoff_result(reply)
    if reply.no_speech:  # the staged file goes after this: the person has to be told now
        result["no_speech"] = reply.no_speech
    return result


def _failure_code(exc: Exception) -> str:
    """Stored and shown to the person, so it's a code, never an exception's text."""
    code = getattr(exc, "code", None) or getattr(exc, "detail_code", None)  # the latter: an UploadRejection
    if code is not None:
        return str(getattr(code, "value", code))
    if isinstance(exc, uploads.UploadRejected):
        return str(exc)
    return "upload.handoff_failed"


async def _keep_renewed(session: uploads.UploadSession) -> None:
    """Until cancelled: this handoff is still running, however long it takes (#24053)."""
    while True:
        await asyncio.sleep(uploads.SESSION_TTL_S / 4)
        try:
            if not await asyncio.to_thread(uploads.renew_handoff, session):
                return
        except Exception as exc:  # tried again long before the session counts as lost
            logger.warning("Upload %s: its handoff could not be renewed: %s", session.id, type(exc).__name__)


async def _hand_over(kb, request: Request, session: uploads.UploadSession, user: dict | None) -> None:
    renewal = asyncio.create_task(_keep_renewed(session), name="upload-handoff-renewal")
    try:
        record = await _handed_over(kb, request, session, user)
    finally:
        renewal.cancel()
    if not await asyncio.to_thread(record):
        logger.warning("Upload %s: another handoff took over, so this one's result is not recorded", session.id)


async def _handed_over(kb, request: Request, session: uploads.UploadSession, user: dict | None) -> Callable[[], bool]:
    """Hand the file over; how to record the way it went."""
    try:
        await asyncio.to_thread(uploads.verify_checksum, session)
        if session.params["target"] == "document":
            result = await _hand_to_document(kb, request, session, user)
        else:
            result = await _hand_to_transcript(kb, request, session, user)
    except Exception as exc:  # recorded for the person polling; the file stays for another try
        logger.exception("Upload %s could not be handed over", session.id)
        return partial(uploads.record_handoff_failure, session, _failure_code(exc))
    return partial(uploads.record_handoff, session, result)


def _release(session: uploads.UploadSession) -> None:
    """Record the attempt as failed, so that the person can try again or cancel. Blocking."""
    try:
        uploads.record_handoff_failure(session, "upload.handoff_failed")
    except (uploads.UploadBusy, OSError) as exc:  # no renewal runs for it, so it counts as lost in time
        logger.error(
            "Upload %s stays held until its handoff counts as lost, then it can be tried again or removed: %s",
            session.id,
            type(exc).__name__,
        )


def _drop_refused(session: uploads.UploadSession) -> None:
    """Remove a refused upload; one that cannot be removed is released instead. Blocking."""
    try:
        uploads.discard_refused(session)
    except (uploads.UploadBusy, OSError) as exc:
        logger.warning("A refused upload was not removed: %s", type(exc).__name__)
        _release(session)


async def _settle(step: Callable[[uploads.UploadSession], None], session: uploads.UploadSession) -> None:
    """Run *step* off the event loop, to its end even when the request is cancelled (#17993)."""
    await finish_through_cancel(asyncio.to_thread(step, session), name="upload refusal settlement")


async def _refuse_other_content(session: uploads.UploadSession) -> None:
    """Judge the whole file of a transcript upload, as the attempt that now owns its handoff (#17993).

    Not what its name says: removed and refused with 415, as sending the same bytes again cannot succeed. A file
    that could not be read is not judged: the upload is kept for another try and the answer is 503.
    """
    from media.audio.container import (  # not inert (#17138)
        ContainerMismatchError,
        refusal_message,
        require_file_matches,
    )

    if session.params["target"] != "transcript":
        return
    try:
        await asyncio.to_thread(require_file_matches, uploads.staged_path(session), session.filename)
    except ContainerMismatchError as exc:
        await _settle(_drop_refused, session)
        message = refusal_message(exc.claimed, exc.content)
        detail = {"code": exc.code, "claimed": exc.claimed, "content": exc.content, "message": message}
        raise HTTPException(status_code=415, detail=detail) from exc
    except OSError as exc:
        logger.warning("Upload %s could not be checked: %s", session.id, type(exc).__name__)
        await _settle(_release, session)
        detail = {"code": "upload.handoff_failed", "message": "The upload could not be checked; it was kept"}
        raise HTTPException(status_code=503, detail=detail) from exc
    except BaseException:  # a dropped request too: the session must not stay held
        await _settle(_release, session)
        raise


@router.post("/{upload_id}/complete", status_code=202)
async def complete_upload(
    upload_id: str,
    request: Request,
    background: BackgroundTasks,
    _admin: bool = Depends(check_admin_permission),
) -> dict:
    """Every byte is here: check it, and hand it to the knowledge base. Poll the session for the result."""
    from api.knowledge import get_or_create_knowledge_base

    user = get_auth_middleware().get_user_from_request(request)  # once: the sign-in may end before the handoff
    session = await asyncio.to_thread(_session_of, upload_id, _owner_id(user))
    kb = await get_or_create_knowledge_base(request.app, force_refresh=False)
    if kb is None:
        raise HTTPException(status_code=503, detail="Knowledge base not initialized")
    try:
        session = await uploads.begin_handoff(session)
    except uploads.UploadOffsetMismatch as exc:
        raise HTTPException(status_code=409, detail={"received": exc.received}) from exc
    except (uploads.UploadRejected, uploads.UploadBusy) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await _refuse_other_content(session)  # after taking ownership: one attempt judges the complete file
    background.add_task(_hand_over, kb, request, session, user)
    return uploads.describe_upload(session)


@router.delete("/{upload_id}")
async def cancel_upload(upload_id: str, request: Request, _admin: bool = Depends(check_admin_permission)) -> dict:
    """The person gives up on their own upload, which removes what was staged."""
    session = _session(upload_id, request)
    try:
        await asyncio.to_thread(uploads.cancel_session, session)
    except (uploads.UploadRejected, uploads.UploadBusy) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"upload_id": upload_id, "cancelled": True}
