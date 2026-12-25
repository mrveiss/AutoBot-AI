# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the worker does for a handed-over recording: fetch its link, then add it to the knowledge base (#23731)."""

import asyncio
import json
import os
import shutil
from pathlib import Path

from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_constants import SecurityConstants
from knowledge.write_scope import internal_write_scope
from media.audio.decode import UndecodableAudioError, sniff_suffix
from media.audio.work_dir import decode_work_dir, write_file
from transcriber.database import Database
from transcriber.export.segments import build_segment_list

logger = get_logger(__name__)


#: Enough of a file to name its container.
HEAD_BYTES = 16
#: What a recording shows when its transcript is there and the knowledge base add is not.
KB_FAILURE_STAGE = "KnowledgeBase"
KB_FAILURE_REASON = "The transcript is ready, but adding it to the knowledge base failed. Push it again."
KB_SIMILAR_REASON = (
    "The knowledge base kept an earlier, nearly identical text, so this version was not added. "
    "Remove or edit the earlier entry, then push again."
)


class SimilarTextKept(RuntimeError):
    """The knowledge base answered "duplicate" with an entry whose text is not this one."""


#: Suffixes one demuxer reads alike, so the uploader's own name for the container is kept.
_SAME_CONTAINER = ({".mp4", ".m4a"}, {".webm", ".mkv"})


def handover_of(recording: dict) -> dict | None:
    """The note of a handed-over recording; None for one uploaded on the transcriber page.

    A note that cannot be read is still a note: ``{}``, so the recording stays on this host.
    """
    note = recording.get("handover")
    if note is None:
        return None
    try:
        value = json.loads(note)
    except ValueError:
        value = None
    if not isinstance(value, dict):
        logger.warning("Recording %s: its handover note cannot be read", recording.get("id"))
        return {}
    return value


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


def _move_into_store(source: str, dest: Path) -> str:
    """Move *source* to *dest*, which may be on another volume; *dest* is only ever a whole file. BLOCKING."""
    part = dest.with_name(f".{dest.name}.part")
    try:
        shutil.move(source, part)  # a copy, when the work directory is elsewhere
        os.replace(part, dest)
    finally:
        part.unlink(missing_ok=True)
    return str(dest)


def _title_fields(recording: dict, extra: dict) -> dict:
    """The fields that take the fetched title, when the caller gave none."""
    note = handover_of(recording) or {}
    title = str(extra.get("title") or "").strip()
    if not title or "kb" not in note or note["kb"].get("title"):
        return {}
    note["kb"]["title"] = title
    return {"filename": title, "handover": json.dumps(note)}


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

    # A work directory: a worker killed mid-download leaves one that the next start removes.
    with decode_work_dir() as work_dir:
        fetched, extra = await download_source(url, work_dir)
        head = await asyncio.to_thread(_read_head, fetched)
        dest = path.with_suffix(stored_suffix(head, fetched))
        await write_file(lambda: _move_into_store(fetched, dest))
    await db.update_recording_fields(recording["id"], filepath=str(dest), **_title_fields(recording, extra))
    return str(dest)


async def _add_to_kb(db: Database, recording: dict, note: dict) -> dict | None:
    """What the ingest answered; None when no speech was found."""
    segments = await build_segment_list(recording["id"], db)
    text = " ".join(s["text"].strip() for s in segments if s["text"].strip())
    if not text:
        logger.info("Recording %s: no speech was found, nothing to add to the knowledge base", recording["id"])
        return None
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
        result = await ingest_in_kb(kb, text, metadata)
    if result.get("status") == "duplicate" and not await _holds_text(kb, result["fact_id"], text):
        raise SimilarTextKept()
    return result


async def _holds_text(kb, fact_id: str, text: str) -> bool:
    """Whether the stored entry reads exactly as *text* would be stored."""
    from knowledge.ingest_sanitize import sanitize_fact_content

    fact = await asyncio.to_thread(kb.get_fact, fact_id)
    return bool(fact) and fact["content"] == sanitize_fact_content(text, {})[0]


async def add_handed_over(db: Database, recording: dict, collection_id: str, pushed_by: str) -> dict | None:
    """Add the entry the recording was handed over for, and keep the outcome on the recording.

    Raises when it was not stored whole; adding it again stores the same text once.
    """
    try:
        result = await _add_to_kb(db, recording, handover_of(recording))
        if result and result.get("status") == "partial":
            raise RuntimeError("only part of the transcript was stored")
    except Exception as exc:
        reason = KB_SIMILAR_REASON if isinstance(exc, SimilarTextKept) else KB_FAILURE_REASON
        await db.update_recording_fields(recording["id"], failure_stage=KB_FAILURE_STAGE, failure_reason=reason)
        raise
    if result:
        await db.create_kb_push(recording["id"], collection_id, pushed_by)
    await db.update_recording_fields(recording["id"], failure_stage=None, failure_reason=None)
    return result


async def deliver_to_kb(db: Database, recording_id: int) -> bool:
    """True when the recording is transcribed and was to go to the knowledge base; it is added once.

    A failure shows on the recording (``failure_reason``) and leaves it "not pushed", where the user can push it.
    """
    recording = await db.get_recording(recording_id)
    if not recording or recording["status"] != "complete":
        return False
    note = handover_of(recording)
    if not note or "kb" not in note:
        return False
    if await db.get_latest_kb_push(recording_id) is None:
        try:
            await add_handed_over(db, recording, "", recording["user_id"])
        except Exception:
            logger.error("Recording %s was not added to the knowledge base", recording_id, exc_info=True)
    return True
