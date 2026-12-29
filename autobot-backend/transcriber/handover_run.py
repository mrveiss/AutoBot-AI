# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the worker does for a handed-over recording: fetch its link, then add it to the knowledge base (#23731)."""

import asyncio
import contextlib
import errno
import fcntl
import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import BinaryIO

from autobot_shared.doc_chunking import chunk_plain_text
from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.path_validator import validate_path
from autobot_shared.ssot_constants import SecurityConstants
from knowledge.write_scope import caller_write_scope
from media.audio.container import ContainerMismatchError, family, require_file_matches
from media.audio.decode import UndecodableAudioError, sniff_suffix
from media.audio.disk_reserve import require_disk_reserve
from media.audio.work_dir import decode_work_dir, write_file
from transcriber.database import Database
from transcriber.export.segments import build_segment_list

logger = get_logger(__name__)


#: The name :func:`part_path` gives: hidden, the stored file's 32 hex digits and suffix, then ``.part``.
_PART_NAME = re.compile(r"\.[0-9a-f]{32}\.(\w+)\.part")
#: Listed files tried again in one pass.
_RETRY_BATCH = 50
#: Enough of a file to name its container.
HEAD_BYTES = 16
#: What a recording shows when its transcript is there and the knowledge base add is not.
KB_FAILURE_STAGE = "KnowledgeBase"
KB_FAILURE_REASON = "The transcript is ready, but adding it to the knowledge base failed. Push it again."
KB_SIMILAR_REASON = (
    "The knowledge base kept an earlier, nearly identical text, so this version was not added. "
    "Remove or edit the earlier entry, then push again."
)


class RecordingDeleted(FileNotFoundError):
    """The recording was deleted while its file was fetched: there is nothing left to transcribe."""


class SimilarTextKept(RuntimeError):
    """The knowledge base answered "duplicate" with an entry whose text is not this one."""


class KbAddRunning(RuntimeError):
    """Another process is adding this recording now."""


class KbStoredPartly(RuntimeError):
    """Only *stored* of *total* parts of the transcript were stored; *duplicate* of those were there before."""

    def __init__(self, stored: int, total: int, duplicate: int = 0) -> None:
        super().__init__("only part of the transcript was stored")
        self.stored, self.total, self.duplicate = stored, total, duplicate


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
    # names one demuxer reads alike keep the uploader's own
    if own in SecurityConstants.ALLOWED_AUDIO_EXTENSIONS and (not found or family(own) == family(found)):
        return own
    if not found:
        raise UndecodableAudioError("Unrecognised audio container")
    return found


def _read_head(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read(HEAD_BYTES)


def _read_checked_head(path: str) -> bytes:
    """:func:`_read_head` of a file that is an audio or video container (#17993); its remote name claims nothing."""
    try:
        require_file_matches(path, "", hint=path)
    except ContainerMismatchError as exc:
        raise UndecodableAudioError(str(exc)) from exc
    return _read_head(path)


def part_path(dest: Path) -> Path:
    """Where a copy from another volume is written until it is whole."""
    return dest.with_name(f".{dest.name}.part")


def _open_locked(part: Path) -> BinaryIO:
    """*part* opened, locked and only then emptied; one removed or replaced while waiting is opened anew."""
    while True:
        out = os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o666), "wb")
        fcntl.flock(out, fcntl.LOCK_EX)
        with contextlib.suppress(FileNotFoundError):
            if os.path.samestat(os.fstat(out.fileno()), os.stat(part)):
                out.truncate()
                return out
        out.close()


def _copy_across(source: str, dest: Path) -> None:
    """Copy onto another volume by way of a partial file, held locked while it is written. BLOCKING."""
    require_disk_reserve(str(dest.parent), os.path.getsize(source))
    part = part_path(dest)
    with _open_locked(part) as out, open(source, "rb") as src:
        try:
            shutil.copyfileobj(src, out)
            out.flush()
            os.replace(part, dest)
        except BaseException:
            part.unlink(missing_ok=True)  # still ours: the lock is held
            raise


def _move_into_store(source: str, dest: Path) -> str:
    """Move *source* to *dest*; *dest* is only ever a whole file. BLOCKING.

    A rename where it can be one. Volumes can share a device and still refuse it, so the refusal decides.
    """
    try:
        os.replace(source, dest)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        _copy_across(source, dest)
    return str(dest)


def _remove_if_left(part: Path) -> bool:
    try:
        descriptor = os.open(part, os.O_RDWR | os.O_NOFOLLOW)
    except OSError:
        return False
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not os.path.samestat(os.fstat(descriptor), os.stat(part)):
            return False  # removed and made anew since it was opened: the lock is not on the file of this name
        part.unlink(missing_ok=True)
        return True
    except OSError as exc:  # BlockingIOError: being written now
        logger.debug("Left %s in place: %s", part.name, type(exc).__name__)
        return False
    finally:
        os.close(descriptor)


def remove_abandoned_parts(upload_dir: Path) -> int:
    """Remove the partial copies of processes that ended while copying. BLOCKING.

    Only a name this module makes: a hidden ``.part`` of a stored audio file's name, which no upload has.
    """
    removed = 0
    for part in upload_dir.glob(".*.part"):
        found = _PART_NAME.fullmatch(part.name)
        if found and f".{found.group(1)}" in SecurityConstants.ALLOWED_AUDIO_EXTENSIONS:
            removed += _remove_if_left(part)
    if removed:
        logger.info("Removed %d partial copies left in the upload directory", removed)
    return removed


#: What a listed file that was never moved into the store answers; it may still come.
_NOT_THERE = "it has not arrived"


def _unlink_audio(filepath: str, arriving: bool = False) -> str | None:
    """Remove the file and its partial copy; a fixed reason when that may not or cannot be done. BLOCKING."""
    from transcriber.upload_security import get_upload_base_dir

    try:
        validate_path(filepath, allowed_roots=[str(get_upload_base_dir())])
    except ValueError:
        return "it is outside the media directory"
    try:
        path = Path(filepath)
        if arriving and not (path.exists() or part_path(path).exists()):
            return _NOT_THERE
        path.unlink(missing_ok=True)
        part_path(path).unlink(missing_ok=True)  # a fetched file caught on its way in
    except OSError as exc:
        return type(exc).__name__
    return None


async def _remove_listed(db: Database, recording_id: int, filepath: str) -> None:
    """One listed file: removed, or kept and put back. A file a recording names is never removed."""
    name = os.path.basename(filepath)
    # Read first: a fetch names its file before it stops being listed as arriving, so one that ends now is seen below.
    arriving = await db.file_is_arriving(filepath)
    if await db.names_file(filepath):
        logger.warning("The audio %s of deleted recording %s is kept: a recording names it", name, recording_id)
        await db.put_back_file(filepath)
        return
    if arriving and await db.get_recording(recording_id) is not None:
        await db.put_back_file(filepath)  # its fetch may be moving it in now
        return
    refused = await asyncio.to_thread(_unlink_audio, filepath, arriving)
    if refused:
        level = logger.debug if refused == _NOT_THERE else logger.warning
        level("The audio %s of deleted recording %s was not removed: %s", name, recording_id, refused)
        await db.put_back_file(filepath)
        return
    await db.forget_removed_file(filepath)


async def _remove_each(db: Database, files: list[tuple[int, str]]) -> None:
    for recording_id, filepath in files:
        try:
            await _remove_listed(db, recording_id, filepath)
        except Exception as exc:  # it stays listed, and the others are still tried
            logger.warning("The audio of deleted recording %s was not removed: %s", recording_id, type(exc).__name__)


async def remove_audio(db: Database, deleted: list[tuple[int, str]]) -> None:
    """Remove the files of *deleted*, then try again some listed earlier. Startup passes none."""
    await _remove_each(db, deleted)
    just_tried = {filepath for _, filepath in deleted}
    try:
        listed = [entry for entry in await db.files_to_remove() if entry[1] not in just_tried]
    except Exception as exc:
        logger.warning("The files still to remove could not be read: %s", type(exc).__name__)
        return
    await _remove_each(db, listed[:_RETRY_BATCH])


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
        # Apart from the directory's own lock file, which the video-site downloader would take for the media.
        media_dir = os.path.join(work_dir, "media")
        await asyncio.to_thread(os.mkdir, media_dir)
        fetched, extra = await download_source(url, media_dir)
        head = await asyncio.to_thread(_read_checked_head, fetched)
        dest = path.with_suffix(stored_suffix(head, fetched))
        await _install(db, recording["id"], fetched, dest, _title_fields(recording, extra))
    return str(dest)


async def _install(db: Database, recording_id: int, fetched: str, dest: Path, fields: dict) -> None:
    """Move the fetched file into the store and name it on the row. It is listed until the row names it."""
    await db.note_arriving_file(recording_id, str(dest))
    named = False
    try:
        await write_file(lambda: _move_into_store(fetched, dest))
        with contextlib.suppress(KeyError):  # the row is gone: settled and said below
            await db.update_recording_fields(recording_id, filepath=str(dest), **fields)
    finally:
        named = await asyncio.shield(_settle(db, recording_id, dest))
    if not named:
        raise RecordingDeleted("The recording was deleted while its file was fetched")


async def _settle(db: Database, recording_id: int, dest: Path) -> bool:
    """True when the row names *dest*. Otherwise no row will: this run removes the file it moved."""
    recording = await db.get_recording(recording_id)
    named = recording is not None and recording["filepath"] == str(dest)
    if not named:
        refused = await asyncio.to_thread(_unlink_audio, str(dest))
        if refused:
            logger.warning("The audio %s of recording %s was not removed: %s", dest.name, recording_id, refused)
            return False
    await db.forget_removed_file(str(dest))
    return named


async def _current_role(user_id: str) -> str | None:
    """The role the account holds now; None when it may not act."""
    from services.workflow_automation.command_step import current_role  # the account lookup login uses

    return await current_role(user_id)


async def _principal_for_run(recording: dict, note: dict) -> dict:
    """Who handed the recording over (without that, its owner), in the role that account holds when this runs.

    A role stored at handover is never used: the account may have been demoted since. None when it cannot be read.
    """
    by = note.get("by") or {}
    user_id = by.get("user_id") or recording["user_id"]
    try:
        role = await _current_role(user_id)
    except Exception as exc:
        logger.warning("Recording %s: the account's role could not be read: %s", recording["id"], type(exc).__name__)
        role = None
    return {"user_id": user_id, "org_id": by.get("org_id"), "role": role}


async def _add_to_kb(db: Database, recording: dict, note: dict, principal: dict | None) -> dict | None:
    """What the ingest answered; None when no speech was found."""
    segments = await build_segment_list(recording["id"], db)
    text = " ".join(s["text"].strip() for s in segments if s["text"].strip())
    if not text:
        logger.info("Recording %s: no speech was found, nothing to add to the knowledge base", recording["id"])
        return None
    from knowledge import get_knowledge_base
    from knowledge.kb_ingest_result import ingest_in_kb

    entry = note["kb"]
    by = principal or await _principal_for_run(recording, note)
    source = note.get("url") or recording["filename"]
    metadata = {
        "title": entry["title"] or recording["filename"],
        "source": source,
        "category": entry["category"],
        "tags": entry["tags"],
        "type": "audio_transcript",
        "audio_source": source,
        # Named here because an admin's write is stored as given: without an owner nobody could read it back.
        "owner_id": by["user_id"],
    }
    if by["org_id"]:
        metadata["organization_id"] = by["org_id"]
    kb = await get_knowledge_base()
    # The title, category and tags are a caller's: written and read back with that caller's rights (#19517, #16654).
    with caller_write_scope(by["user_id"], by["org_id"], by["role"]):
        result = await ingest_in_kb(kb, text, metadata)
    await _require_this_text(kb, result, text, by)
    return result


async def _require_this_text(kb, result: dict, text: str, principal: dict) -> None:
    """Raise when a part answered with an earlier fact does not read, to *principal*, as this part of *text*.

    A fact they may not read is raised as any other failure: the recording must not say that one exists.
    """
    from knowledge.document_ingest import KB_CHUNK_MAX_TOKENS
    from knowledge.ingest_sanitize import sanitize_fact_content
    from knowledge.kb_ingest_result import reused_parts

    reused = reused_parts(result)
    if not reused:
        return
    chunks = chunk_plain_text(text, KB_CHUNK_MAX_TOKENS)  # the cut the ingest made
    for index, fact_id in reused:
        held = await _readable_content(kb, fact_id, principal)
        if held is None:
            raise RuntimeError("the knowledge base did not store this part")
        if held != sanitize_fact_content(chunks[index] if len(chunks) > 1 else text, {})[0]:
            raise SimilarTextKept()


async def _readable_content(kb, fact_id: str, principal: dict) -> str | None:
    """The text of *fact_id* when *principal* may read it; None when not, or when there is none.

    An admin gets no bypass (#16654): this is no read API, and only what the person can see themselves counts.
    """
    from knowledge.search_filters import can_read_fact_as_person, object_metadata

    fact = await asyncio.to_thread(kb.get_fact, fact_id)
    manager = getattr(kb, "ownership_manager", None)
    if not fact or manager is None:
        return None
    metadata = object_metadata(fact_id, fact.get("metadata"))
    if not await can_read_fact_as_person(manager, fact_id, metadata, principal):
        return None
    return fact["content"]


async def _keep_claim(db: Database, recording_id: int, owner: str, every: float) -> None:
    """Refresh the claim while the add goes on, so that only a dead process's claim grows old."""
    while True:
        await asyncio.sleep(every)
        try:
            await db.refresh_kb_add(recording_id, owner, time.time())
        except Exception:
            logger.warning("Could not refresh the claim on recording %s", recording_id, exc_info=True)


async def add_handed_over(
    db: Database,
    recording: dict,
    collection_id: str,
    pushed_by: str,
    *,
    principal: dict | None = None,
    owner: str | None = None,
    only_unpushed: bool = False,
) -> dict | None:
    """Add the entry the recording was handed over for, and keep the outcome on the recording.

    One owner at a time: raises ``KbAddRunning`` while another adds it. *owner* names a worker's run, which
    takes its own claim over when it is handed out again; without one the caller is a new owner. *principal* is
    who the write is made as; a worker's run passes none. With
    *only_unpushed*, one already pushed is left as it is. Raises when it was not stored whole.
    """
    owner = owner or uuid.uuid4().hex
    now = time.time()
    lasts = float(env("AUTOBOT_TRANSCRIBER_KB_CLAIM_SECONDS"))
    if not await db.claim_kb_add(recording["id"], owner, now, stale_before=now - lasts):
        raise KbAddRunning()
    keeper = asyncio.ensure_future(_keep_claim(db, recording["id"], owner, lasts / 3))
    try:
        if only_unpushed and await db.get_latest_kb_push(recording["id"]) is not None:
            return None
        return await _add_and_record(db, recording, collection_id, pushed_by, principal)
    finally:
        keeper.cancel()
        await db.release_kb_add(recording["id"], owner)


async def _add_and_record(
    db: Database, recording: dict, collection_id: str, pushed_by: str, principal: dict | None
) -> dict | None:
    try:
        result = await _add_to_kb(db, recording, handover_of(recording), principal)
        if result and result.get("status") == "partial":
            from knowledge.kb_ingest_result import reused_parts

            stored, total = result.get("chunks_stored") or 0, result.get("chunks_total") or 0
            raise KbStoredPartly(stored, total, len(reused_parts(result)))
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
        owner = f"run:{recording['run_id']}"
        try:
            await add_handed_over(db, recording, "", recording["user_id"], owner=owner, only_unpushed=True)
        except KbAddRunning:
            # Not done: should the other one die, the recording says that it was not added.
            logger.warning("Recording %s is being added to the knowledge base by another", recording_id)
            await db.fail_held_kb_add(recording_id, owner, KB_FAILURE_STAGE, KB_FAILURE_REASON)
        except Exception:
            logger.error("Recording %s was not added to the knowledge base", recording_id, exc_info=True)
    return True
