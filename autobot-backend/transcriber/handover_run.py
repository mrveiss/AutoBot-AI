# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the worker does for a handed-over recording: fetch its link, then add it to the knowledge base (#23731)."""

import asyncio
import json
import os
import tempfile
from pathlib import Path

from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_constants import SecurityConstants
from knowledge.write_scope import internal_write_scope
from media.audio.decode import UndecodableAudioError, sniff_suffix
from transcriber.database import Database
from transcriber.export.segments import build_segment_list

logger = get_logger(__name__)


#: Enough of a file to name its container.
HEAD_BYTES = 16
#: Suffixes one demuxer reads alike, so the uploader's own name for the container is kept.
_SAME_CONTAINER = ({".mp4", ".m4a"}, {".webm", ".mkv"})


def handover_of(recording: dict) -> dict | None:
    """The note of a handed-over recording; None for one uploaded on the transcriber page."""
    note = recording.get("handover")
    return None if note is None else json.loads(note)


def stored_suffix(head: bytes, filename: str) -> str:
    """The suffix to store a file under: what its first bytes say, since ffmpeg picks the demuxer by it."""
    own = Path(filename).suffix.lower()
    try:
        found = sniff_suffix(head)
    except UndecodableAudioError:
        found = ""
    alike = any({own, found} <= pair for pair in _SAME_CONTAINER)
    if own in SecurityConstants.ALLOWED_AUDIO_EXTENSIONS and (not found or own == found or alike):
        return own
    if not found:
        raise UndecodableAudioError("Unrecognised audio container")
    return found


def _read_head(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read(HEAD_BYTES)


async def fetch_source(db: Database, recording: dict) -> str:
    """The recording's file, downloading it first when only a link was handed over.

    The download stops on no progress or a full disk, not on total time, and leaves nothing behind then.
    """
    path = Path(recording["filepath"])
    url = (handover_of(recording) or {}).get("url")
    if not url or await asyncio.to_thread(path.is_file):
        return str(path)
    # Imported here: the connector package pulls the decode and speech stacks (#17138).
    from knowledge.connectors.audio_connector import download_source

    with tempfile.TemporaryDirectory(dir=path.parent) as work_dir:  # beside the store, never in memory
        fetched, _extra = await download_source(url, work_dir)
        head = await asyncio.to_thread(_read_head, fetched)
        dest = path.with_suffix(stored_suffix(head, fetched))
        await asyncio.to_thread(os.replace, fetched, dest)
    await db.update_recording_fields(recording["id"], filepath=str(dest))
    return str(dest)


async def _add_to_kb(db: Database, recording: dict, note: dict) -> None:
    segments = await build_segment_list(recording["id"], db)
    text = " ".join(s["text"].strip() for s in segments if s["text"].strip())
    if not text:
        logger.info("Recording %s: no speech was found, nothing to add to the knowledge base", recording["id"])
        return
    from knowledge import get_knowledge_base
    from knowledge.kb_ingest_result import ingest_in_kb

    entry = note["kb"]
    source = note.get("url") or recording["filename"]
    metadata = {
        "title": entry["title"] or recording["filename"],
        "source": source,
        "category": entry["category"],
        "tags": entry["tags"],
        "type": "audio_transcript",
        "audio_source": source,
    }
    kb = await get_knowledge_base()
    with internal_write_scope():  # the admin routes that hand over set no owner on their direct writes either
        await ingest_in_kb(kb, text, metadata)
    await db.create_kb_push(recording["id"], "", recording["user_id"])


async def deliver_to_kb(db: Database, recording_id: int) -> bool:
    """True when the recording is transcribed and was to go to the knowledge base; it is added once.

    A failure is logged and leaves the recording "not pushed" (``/kb/status``), where the user can push it.
    """
    recording = await db.get_recording(recording_id)
    if not recording or recording["status"] != "complete":
        return False
    note = handover_of(recording)
    if not note or "kb" not in note:
        return False
    if await db.get_latest_kb_push(recording_id) is None:
        try:
            await _add_to_kb(db, recording, note)
        except Exception:
            logger.error("Recording %s was not added to the knowledge base", recording_id, exc_info=True)
    return True
