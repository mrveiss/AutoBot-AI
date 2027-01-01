# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A long upload or a link, stored as a transcriber recording for the background run (#23731).

The request side; :mod:`transcriber.handover_run` is the worker's. A recording with a ``handover`` note was
not made on the transcriber page: its audio goes to no external speech provider. The note is written with the
row itself, and once the row exists its file is never deleted here.
"""

import asyncio
import json
import os
import re
import sqlite3
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import urlparse

from fastapi import HTTPException, Request

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from autobot_shared.principal import resolve_principal_id
from media.audio.container import ContainerMismatchError, refusal_message, require_bytes_match
from media.audio.disk_reserve import MediaLimitError, require_disk_reserve
from media.audio.long_upload import is_long_upload
from media.audio.work_dir import write_file
from transcriber.database import Database
from transcriber.deps import resolve_user_id
from transcriber.handover_run import HEAD_BYTES, stored_suffix
from transcriber.routes.runs import QUEUE_FAILURE_STAGE, enqueue_transcription

logger = get_logger(__name__)

#: The project, one per user, that holds what was handed over, so its owner finds it on the transcriber page.
HANDOVER_PROJECT = "Long uploads"
#: The run a new recording is queued as: the column's default.
_FIRST_RUN = 0
_LANGUAGE = re.compile(r"[a-z]{2,3}")
_NOT_SENT = "The recording was saved but not sent for processing; run it again."
#: A long upload that was not to be kept (#20976): refused before anything is written.
TOO_LONG_CODE = "voice.clip_too_long"
_TOO_LONG = "This recording is too long to be recognised without being saved."
_QUEUE_UNAVAILABLE = (
    "The recording was saved, but the task queue is unavailable. Run it again from the transcriber page once it "
    "is back."
)


@dataclass(frozen=True)
class KbEntry:
    """How the transcript is added to the knowledge base once the run is done."""

    title: str
    category: str
    tags: list


@dataclass(frozen=True)
class _NewRecording:
    user_id: str
    dest: Path
    filename: str
    note: dict
    language: str | None


def _language_code(value: str | None) -> str | None:
    """The language the user asked for, as a code a run takes; None for none, ``auto`` or anything else."""
    code = (value or "").strip().split("-")[0].lower()
    return code if _LANGUAGE.fullmatch(code) else None


def _kb_note(user: dict, kb: KbEntry) -> dict:
    """The entry to add, and who asked: the background write is theirs."""
    org_id = user.get("org_id")
    by = {"user_id": resolve_principal_id(user), "org_id": str(org_id) if org_id else None}
    return {"kb": asdict(kb), "by": by}


def _new_path(request: Request, suffix: str) -> Path:
    # Absolute: create_recording refuses a relative path, and the path guard allows only this directory.
    return Path(request.app.state.transcriber_upload_dir).resolve() / f"{uuid.uuid4().hex}{suffix}"


def _write(dest: Path, data: bytes) -> str:
    require_disk_reserve(str(dest.parent), len(data))
    try:
        dest.write_bytes(data)
    except BaseException:
        dest.unlink(missing_ok=True)  # this partial file only
        raise
    return str(dest)


async def _mark_not_sent(db: Database, recording_id: int) -> None:
    """Show on the recording that the hand-over's run is not queued; a later or started run is left alone."""
    await db.fail_unsent_run(recording_id, _FIRST_RUN, QUEUE_FAILURE_STAGE, _NOT_SENT)


async def _close_cancelled(db: Database, insert: asyncio.Future, dest: Path) -> None:
    """For a caller that left during the write: mark the row not sent, or remove the file no row names."""
    try:
        recording_id = await insert
    except Exception:
        dest.unlink(missing_ok=True)
        raise
    await _mark_not_sent(db, recording_id)


async def _create(db: Database, new: _NewRecording) -> int:
    """The recording row, note and language in the same write. The upload is removed when no row can name it."""
    try:
        try:
            return await _insert(db, new)
        except sqlite3.IntegrityError:  # the automatic project was deleted meanwhile: it is made again
            return await _insert(db, new)
    except Exception:
        new.dest.unlink(missing_ok=True)  # the row was not written
        raise


async def _insert(db: Database, new: _NewRecording) -> int:
    try:
        project_id = await db.project_named(HANDOVER_PROJECT, user_id=new.user_id)
    except asyncio.CancelledError:
        new.dest.unlink(missing_ok=True)  # no row can name it yet
        raise
    insert = asyncio.ensure_future(
        db.create_recording(
            project_id,
            new.filename,
            str(new.dest),
            user_id=new.user_id,
            handover=json.dumps(new.note),
            requested_language=new.language,
        )
    )
    try:
        return await asyncio.shield(insert)
    except asyncio.CancelledError:
        await asyncio.shield(_close_cancelled(db, insert, new.dest))  # a second cancellation leaves it running
        raise


async def _queue(db: Database, new: _NewRecording) -> int:
    """Create the recording and send it to the worker; 503 when it cannot be sent, the recording kept."""
    recording_id = await _create(db, new)
    try:
        sent = await enqueue_transcription(db, recording_id, _FIRST_RUN)
    except BaseException:
        await asyncio.shield(_mark_not_sent(db, recording_id))
        raise
    if not sent:
        detail = {"code": "queue_unavailable", "message": _QUEUE_UNAVAILABLE, "recording_id": recording_id}
        raise HTTPException(status_code=503, detail=detail)
    logger.info("Handed recording_id=%s over to the background run", recording_id)
    return recording_id


def _require_content(data: bytes, filename: str) -> None:
    """415 unless *data* is the kind of file *filename* says: a mismatch is refused, never renamed (#17993)."""
    try:
        require_bytes_match(data, filename)
    except ContainerMismatchError as exc:
        raise HTTPException(status_code=415, detail=refusal_message(exc.claimed, exc.content)) from exc


async def refuse_if_long(request: Request, data: bytes) -> None:
    """413 for an upload :func:`queue_if_long` would keep; for a caller whose audio must not be saved (#20976)."""
    if getattr(request.app.state, "transcriber_db", None) is None:
        return
    try:
        long = await is_long_upload(data)
    except MediaLimitError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.user_message) from exc
    if long:
        raise HTTPException(status_code=413, detail={"code": TOO_LONG_CODE, "message": _TOO_LONG})


async def queue_if_long(
    request: Request, user: dict, data: bytes, filename: str, kb: KbEntry | None = None, language: str | None = None
) -> int | None:
    """The new recording's id for a long upload; None when the caller is to take it itself."""
    db = getattr(request.app.state, "transcriber_db", None)
    if db is None:
        return None
    try:
        if not await is_long_upload(data):
            return None
        user_id = resolve_user_id(user)  # it can refuse, so before anything is written
        await asyncio.to_thread(_require_content, data, filename)
        dest = _new_path(request, stored_suffix(data[:HEAD_BYTES], filename))
        await write_file(lambda: _write(dest, data))
    except MediaLimitError as exc:
        logger.error("A long upload was not taken: %s", exc)
        raise HTTPException(status_code=exc.status_code, detail=exc.user_message) from exc
    note = _kb_note(user, kb) if kb else {}
    new = _NewRecording(user_id, dest, filename or dest.name, note, _language_code(language))
    return await _queue(db, new)


def _broker_reachable() -> bool:
    """Whether the task broker takes a connection now. BLOCKING."""
    from celery_app import celery_app

    wait = float(env("AUTOBOT_TRANSCRIBER_QUEUE_CHECK_SECONDS"))
    try:
        with celery_app.connection_for_write(connect_timeout=wait) as connection:
            connection.ensure_connection(max_retries=1, interval_start=0, interval_step=0, timeout=wait)
    except Exception as exc:
        logger.warning("The task broker is not reachable: %s", type(exc).__name__)
        return False
    return True


async def queue_link(request: Request, user: dict, url: str, kb: KbEntry, language: str | None = None) -> int | None:
    """The new recording's id for a link; its file appears when the worker has fetched it.

    None when there is no store or no broker: the caller then serves the link itself, so that a short one does
    not depend on the queue.
    """
    db = getattr(request.app.state, "transcriber_db", None)
    if db is None or not await asyncio.to_thread(_broker_reachable):
        return None
    user_id = resolve_user_id(user)
    name = kb.title or os.path.basename(urlparse(url).path) or "recording"
    note = {**_kb_note(user, kb), "url": url}
    new = _NewRecording(user_id, _new_path(request, ".link"), name, note, _language_code(language))
    return await _queue(db, new)
