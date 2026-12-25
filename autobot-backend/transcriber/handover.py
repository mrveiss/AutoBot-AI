# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A long upload or a link, stored as a transcriber recording for the background run (#23731).

The request side; :mod:`transcriber.handover_run` is the worker's. A recording with a ``handover`` note was
not made on the transcriber page: its audio goes to no external speech provider.
"""

import asyncio
import json
import os
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import urlparse

from fastapi import HTTPException, Request

from autobot_shared.logging_manager import get_logger
from media.audio.disk_reserve import MediaLimitError, require_disk_reserve
from media.audio.long_upload import is_long_upload
from transcriber.database import Database
from transcriber.deps import resolve_user_id
from transcriber.handover_run import HEAD_BYTES, stored_suffix
from transcriber.routes.runs import enqueue_transcription

logger = get_logger(__name__)

#: The project, one per user, that holds what was handed over, so its owner finds it on the transcriber page.
HANDOVER_PROJECT = "Long uploads"


@dataclass(frozen=True)
class KbEntry:
    """How the transcript is added to the knowledge base once the run is done."""

    title: str
    category: str
    tags: list


def _new_path(request: Request, suffix: str) -> Path:
    # Absolute: create_recording refuses a relative path, and the path guard allows only this directory.
    return Path(request.app.state.transcriber_upload_dir).resolve() / f"{uuid.uuid4().hex}{suffix}"


def _write(dest: Path, data: bytes) -> None:
    require_disk_reserve(str(dest.parent), len(data))
    try:
        dest.write_bytes(data)
    except OSError:
        dest.unlink(missing_ok=True)
        raise


async def _project_of(db: Database, user_id: str) -> int:
    for project in await db.list_projects(user_id, limit=1000):
        if project["name"] == HANDOVER_PROJECT:
            return project["id"]
    return await db.create_project(HANDOVER_PROJECT, "", user_id=user_id)


async def _queue(db: Database, user_id: str, dest: Path, filename: str, note: dict) -> int:
    """Create the recording for *dest* and send it to the worker; a failed send shows on the recording."""
    project_id = await _project_of(db, user_id)
    recording_id = await db.create_recording(project_id, filename, str(dest), user_id=user_id)
    await db.update_recording_fields(recording_id, handover=json.dumps(note))
    recording = await db.get_recording(recording_id)
    await enqueue_transcription(db, recording_id, recording["run_id"])
    logger.info("Handed recording_id=%s over to the background run", recording_id)
    return recording_id


async def queue_if_long(
    request: Request, user: dict, data: bytes, filename: str, kb: KbEntry | None = None
) -> int | None:
    """The new recording's id for a long upload; None when the caller is to take it itself."""
    db = getattr(request.app.state, "transcriber_db", None)
    if db is None:
        return None
    try:
        if not await is_long_upload(data):
            return None
        dest = _new_path(request, stored_suffix(data[:HEAD_BYTES], filename))
        await asyncio.to_thread(_write, dest, data)
    except MediaLimitError as exc:
        logger.error("A long upload was not taken: %s", exc)
        raise HTTPException(status_code=exc.status_code, detail=exc.user_message) from exc
    note = {"kb": asdict(kb)} if kb else {}
    try:
        return await _queue(db, resolve_user_id(user), dest, filename or dest.name, note)
    except BaseException:
        dest.unlink(missing_ok=True)  # no recording names it
        raise


async def queue_link(request: Request, user: dict, url: str, kb: KbEntry) -> int | None:
    """The new recording's id for a link; its file appears when the worker has fetched it."""
    db = getattr(request.app.state, "transcriber_db", None)
    if db is None:
        return None
    name = kb.title or os.path.basename(urlparse(url).path) or "recording"
    note = {"kb": asdict(kb), "url": url}
    return await _queue(db, resolve_user_id(user), _new_path(request, ".link"), name, note)
