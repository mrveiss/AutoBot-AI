# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# autobot-backend/transcriber/routes/recordings.py
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Recording upload, list, delete, audio playback and waveform routes."""

import asyncio
import json
import mimetypes
import time
import uuid
import wave
from pathlib import Path
from typing import AsyncIterator

import aiofiles
import numpy as np
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import StreamingResponse

from autobot_shared.env_registry import env
from autobot_shared.env_utils import env_float_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.path_validator import validate_path
from autobot_shared.ssot_constants import SecurityConstants
from security.upload_filename_policy import require_safe_upload
from transcriber.database import Database
from transcriber.db_runs import run_is_live
from transcriber.deps import authenticate, caller_can_access, caller_id_of, get_transcriber_db_from_request
from transcriber.handover_run import part_path
from transcriber.models import MAX_EXPECTED_SPEAKERS, RecordingOut, RecordingStatus
from transcriber.routes.runs import enqueue_transcription
from transcriber.routes.transcripts import present_recording, present_row
from transcriber.upload_security import MAX_FILE_SIZE
from transcriber.video_probe import with_video_probed

logger = get_logger(__name__)

router = APIRouter(tags=["transcriber-recordings"], dependencies=[Depends(authenticate)])

# Same canonical set the upload security boundary enforces (#13512) — this
# route guard admitting a format the validator rejects would be a gap.
_ALLOWED_EXTENSIONS = SecurityConstants.ALLOWED_AUDIO_EXTENSIONS
_CHUNK_SIZE = 65536
# Progress stream pacing (env-backed, never hard-coded).
# Clamped to the registered ranges: a malformed value falls back to the default
# and a 0/negative poll interval can never turn the loop into a busy DB poll.
# Route-local binding: a test can replace the pause without touching the shared asyncio module.
_sleep = asyncio.sleep
_PROGRESS_POLL_S = env_float_clamped(
    "AUTOBOT_TRANSCRIBER_PROGRESS_POLL_S", 1.0, min_v=0.1, max_v=60.0, positive_finite=True
)


def _upload_dir(request: Request) -> Path:
    # Resolve to absolute: create_recording rejects relative filepaths and the
    # configured dir may be relative under some launch contexts (GH#12310).
    return Path(request.app.state.transcriber_upload_dir).resolve()


@router.post("/projects/{project_id}/recordings", response_model=RecordingOut, status_code=202)
async def upload_recording(
    project_id: int,
    request: Request,
    file: UploadFile = File(...),
    db: Database = Depends(get_transcriber_db_from_request),
    expected_speakers: int | None = Form(None, ge=1, le=MAX_EXPECTED_SPEAKERS),
):
    project = await db.get_project(project_id)
    if not project or not caller_can_access(project, request):
        raise HTTPException(404, "Project not found")
    require_safe_upload(file.filename, _ALLOWED_EXTENSIONS)  # #19088: bare name + audio allow-list
    ext = Path(file.filename).suffix.lower()
    safe_name = f"{uuid.uuid4().hex}{ext}"
    dest = _upload_dir(request) / safe_name
    # GH#12331: enforce MAX_FILE_SIZE during streaming (never buffer the whole
    # upload in memory) — abort and delete the partial file the instant the
    # cumulative byte count crosses the cap, regardless of proxy limits.
    # GH#12417: `finally` (not `except Exception`) so a client disconnect mid-upload
    # — which raises asyncio.CancelledError, a BaseException, not an Exception —
    # still triggers cleanup instead of orphaning the partial file.
    total_bytes = 0
    upload_complete = False
    try:
        async with aiofiles.open(dest, "wb") as f:
            while chunk := await file.read(_CHUNK_SIZE):
                total_bytes += len(chunk)
                if total_bytes > MAX_FILE_SIZE:
                    raise HTTPException(
                        413,
                        f"File exceeds maximum upload size of {MAX_FILE_SIZE // (1024 * 1024)}MB",
                    )
                await f.write(chunk)
        upload_complete = True
    finally:
        if not upload_complete:
            dest.unlink(missing_ok=True)
    # The file is on disk before the DB row exists; unlink the partial upload
    # if the insert fails so a rejected recording never leaks an orphan (GH#12310).
    try:
        rid = await db.create_recording(
            project_id, file.filename or safe_name, str(dest), user_id=caller_id_of(request)
        )
    except Exception:
        dest.unlink(missing_ok=True)
        raise
    if expected_speakers:
        await db.update_recording_fields(rid, expected_speakers=expected_speakers)
    logger.info(
        "Recording uploaded: recording_id=%s project_id=%s filename=%s",
        rid,
        project_id,
        file.filename,
    )

    # GH#10128 F5: a broken broker must not 500 the upload; the recording shows it instead (#23666).
    await enqueue_transcription(db, rid, (await present_recording(rid, db))["run_id"])

    return present_row(RecordingOut, await db.get_recording(rid))


@router.get("/projects/{project_id}/recordings", response_model=list[RecordingOut])
async def list_recordings(
    project_id: int,
    request: Request,
    db: Database = Depends(get_transcriber_db_from_request),
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
):
    project = await db.get_project(project_id)
    if not project or not caller_can_access(project, request):
        raise HTTPException(404, "Project not found")
    rows = await db.list_recordings(project_id, limit=limit, offset=offset)
    return [RecordingOut(**r) for r in rows]


@router.get("/recordings/{recording_id}", response_model=RecordingOut)
async def get_recording(recording_id: int, request: Request, db: Database = Depends(get_transcriber_db_from_request)):
    rec = await db.get_recording(recording_id)
    if not rec or not caller_can_access(rec, request):
        raise HTTPException(404, "Recording not found")
    return RecordingOut(**await with_video_probed(db, rec))


def _progress_event(status: str) -> dict:
    """Map a recording lifecycle state to the SSE payload the UI consumes."""
    if status == RecordingStatus.COMPLETE.value:
        return {"percent": 100, "step": status}
    if status == RecordingStatus.ERROR.value:
        return {"error": True, "step": status}
    return {"percent": 0, "step": status}


async def _progress_stream(recording_id: int, db: Database, request: Request) -> AsyncIterator[str]:
    """Send an SSE event on each status change until the run ends, is abandoned, or the client leaves.

    No time passed is an error (#23731). A comment line on every quiet poll keeps proxies from cutting the stream.
    """
    last = None
    while not await request.is_disconnected():
        rec = await db.get_recording(recording_id)
        if not rec:
            yield f"data: {json.dumps({'error': True, 'step': 'missing'})}\n\n"
            return
        status = rec["status"]
        if status != last:
            last = status
            yield f"data: {json.dumps(_progress_event(status))}\n\n"
        else:
            yield ": keepalive\n\n"
        if status in (RecordingStatus.COMPLETE.value, RecordingStatus.ERROR.value):
            return
        if rec["status"] == "processing" and not run_is_live(rec, time.time()):
            yield f"data: {json.dumps({'error': True, 'step': 'abandoned'})}\n\n"
            return
        await _sleep(_PROGRESS_POLL_S)


@router.get("/recordings/{recording_id}/progress")
async def stream_recording_progress(
    recording_id: int, request: Request, db: Database = Depends(get_transcriber_db_from_request)
):
    """SSE stream of processing progress for a recording (consumed by useSseProgress)."""
    rec = await db.get_recording(recording_id)
    if not rec or not caller_can_access(rec, request):
        raise HTTPException(404, "Recording not found")
    return StreamingResponse(
        _progress_stream(recording_id, db, request),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _remove_audio(filepath: Path) -> None:
    filepath.unlink(missing_ok=True)
    part_path(filepath).unlink(missing_ok=True)  # a fetched file caught on its way in


@router.delete("/recordings/{recording_id}", status_code=204)
async def delete_recording(
    recording_id: int, request: Request, db: Database = Depends(get_transcriber_db_from_request)
):
    rec = await db.get_recording(recording_id)
    if not rec or not caller_can_access(rec, request):
        raise HTTPException(404, "Recording not found")
    _remove_audio(Path(rec["filepath"]))
    try:
        named = await db.delete_recording(recording_id)
    except KeyError:
        raise HTTPException(404, "Recording not found")
    _remove_audio(Path(named))  # a download may have put the file there, or renamed it, since the first look
    logger.info("Recording deleted: recording_id=%s", recording_id)
    return Response(status_code=204)


# ── Audio path validation ─────────────────────────────────────────────────────


def _resolve_audio_path(filepath: str, upload_dir: Path) -> Path:
    """Resolve and validate an audio filepath is within the upload directory.

    Raises HTTPException(404) on path-traversal attempts or missing files.

    #13518: was a second, hand-rolled implementation of path containment
    (``resolve()`` + ``relative_to()``). It was correct, but it would not have
    inherited future hardening of ``path_validator.py`` — the drift that makes
    two implementations of one invariant expensive. Now delegates to the
    canonical helper, which does the same realpath + containment check against
    an allow-list of roots.

    The old body also rejected symlinks explicitly. **That check could never
    fire**: it ran on the output of ``.resolve()``, which follows symlinks, so
    the value tested is always the target and never a link
    (``Path(link).resolve().is_symlink()`` is ``False`` for both live and
    dangling links). Its intent is satisfied anyway — a symlink pointing outside
    the upload directory resolves to a path that fails the containment check,
    and one pointing inside is harmless. Dropped rather than carried across, so
    nobody folds dead code into the shared helper.
    """
    # #13579: NOT converged onto validate_path_or_http, deliberately. That helper
    # answers 400 for every refusal, which is right where the resource's
    # existence is not secret. Here it is: the next line already returns 404 for
    # a file that is missing, so answering anything else for an out-of-bounds
    # path would separate "not yours" from "not there" and let a caller map the
    # upload directory one request at a time. 404 for both is strictly more
    # opaque than the shared default, which is why this stays local rather than
    # becoming a status-code parameter on a helper whose whole point is that the
    # status is not a per-call decision.
    try:
        resolved_file = validate_path(filepath, allowed_roots=[str(upload_dir)])
    except ValueError:
        logger.warning("Path traversal or invalid path rejected: %r", filepath)
        raise HTTPException(404, "Audio file not found")

    if not resolved_file.is_file():
        raise HTTPException(404, "Audio file not found")
    return resolved_file


# ── Waveform generation ───────────────────────────────────────────────────────


#: Frames read at a time while one peak is measured.
_PEAK_BLOCK_FRAMES = 65536

_SAMPLE_TYPES = {1: "B", 2: "h", 4: "i"}


def _peak_of_next(wav: "wave.Wave_read", frames: int, dtype: np.dtype) -> float | None:
    """The largest amplitude in the next *frames* of the first channel, scaled to [0,1]; None at the end."""
    sampwidth, channels = wav.getsampwidth(), wav.getnchannels()
    scale = float((1 << (sampwidth * 8 - 1)) if sampwidth > 1 else 255)
    peak = None
    while frames > 0:
        raw = wav.readframes(min(frames, _PEAK_BLOCK_FRAMES))
        if not raw:
            break
        first = np.frombuffer(raw, dtype=dtype)[::channels]
        peak = max(peak or 0.0, float(np.max(np.abs(first.astype(np.float32) / scale))))
        frames -= first.size
    return peak


def _generate_waveform(path: str, width: int) -> list[float]:
    """Read a WAV file and return up to `width` normalized peak amplitude values in [0,1]. BLOCKING.

    One block is held at a time, whatever the length of the recording.
    Returns an empty list for non-WAV files or on any read error (graceful fallback).
    """
    try:
        with wave.open(path, "rb") as wf:
            typecode = _SAMPLE_TYPES.get(wf.getsampwidth())
            total = wf.getnframes()
            if not typecode or not total:
                return []
            bucket_size = max(1, total // width)
            peaks: list[float] = []
            for _ in range(min(width, total)):
                peak = _peak_of_next(wf, bucket_size, np.dtype(typecode))
                if peak is None:
                    break
                peaks.append(peak)
        return peaks
    except Exception:
        logger.debug("Waveform generation skipped for non-WAV or unreadable file: %s", path)
        return []


# ── Streaming helpers ─────────────────────────────────────────────────────────


async def _file_iterator(path: Path) -> AsyncIterator[bytes]:
    """Yield file contents in fixed-size chunks."""
    async with aiofiles.open(path, "rb") as fh:
        while True:
            chunk = await fh.read(_CHUNK_SIZE)
            if not chunk:
                break
            yield chunk


# ── Audio endpoints ───────────────────────────────────────────────────────────


def stream_recording(rec: dict, request: Request) -> Response:
    """The recording's file, whole or the asked range (RFC 7233), after the path checks; for ``routes/media.py``."""
    audio_path = _resolve_audio_path(rec["filepath"], _upload_dir(request))
    file_size = audio_path.stat().st_size
    content_type, _ = mimetypes.guess_type(str(audio_path))
    content_type = content_type or "application/octet-stream"

    range_header = request.headers.get("Range")
    if not range_header:
        return _whole_file(audio_path, file_size, content_type)
    return _handle_range_request(audio_path, range_header, file_size, content_type)


#: No file has an offset with more digits; ``int`` refuses a text of several thousand.
_MAX_OFFSET_DIGITS = 19


def _parse_range(range_header: str, file_size: int) -> tuple[int, int] | None:
    """``(start, end)`` of one byte range with the end clamped to the file; ``None`` for a header to ignore.

    ``bytes=-N`` is the last N bytes. A start past the end of the file, or an empty suffix, raises 416.
    """
    unit, _, asked = range_header.partition("=")
    first, dash, last = (part.strip() for part in asked.partition("-"))
    if unit.strip() != "bytes" or not dash or not (first or last):
        return None
    if any(part and not (part.isdecimal() and len(part) <= _MAX_OFFSET_DIGITS) for part in (first, last)):
        return None
    if first and last and int(last) < int(first):
        return None
    start = int(first) if first else max(0, file_size - int(last))
    end = min(int(last), file_size - 1) if first and last else file_size - 1
    if start >= file_size or (not first and int(last) == 0):
        raise HTTPException(416, "Range Not Satisfiable", headers={"Content-Range": f"bytes */{file_size}"})
    return start, end


def _whole_file(audio_path: Path, file_size: int, content_type: str) -> StreamingResponse:
    return StreamingResponse(
        _file_iterator(audio_path),
        media_type=content_type,
        headers={"Accept-Ranges": "bytes", "Content-Length": str(file_size)},
    )


def _handle_range_request(audio_path: Path, range_header: str, file_size: int, content_type: str) -> Response:
    """206 Partial Content for one byte range (RFC 7233); a malformed header is ignored."""
    parsed = _parse_range(range_header, file_size)
    if parsed is None:
        return _whole_file(audio_path, file_size, content_type)
    start, end = parsed
    # An open-ended request on a video must not read the whole file into memory (#23668).
    end = min(end, start + env("AUTOBOT_TRANSCRIBER_MEDIA_RANGE_MAX_BYTES") - 1)

    length = end - start + 1
    with audio_path.open("rb") as fh:
        fh.seek(start)
        data = fh.read(length)

    return Response(
        content=data,
        status_code=206,
        media_type=content_type,
        headers={
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Accept-Ranges": "bytes",
            "Content-Length": str(length),
        },
    )


@router.get("/recordings/{recording_id}/audio/waveform")
async def audio_waveform(
    recording_id: int,
    request: Request,
    db: Database = Depends(get_transcriber_db_from_request),
    width: int = Query(1000, ge=1, le=10000),
):
    """Return waveform peak data and speaker segments for timeline visualization."""
    rec = await db.get_recording(recording_id)
    if not rec or not caller_can_access(rec, request):
        raise HTTPException(404, "Recording not found")

    audio_path = _resolve_audio_path(rec["filepath"], _upload_dir(request))
    peaks = await asyncio.to_thread(_generate_waveform, str(audio_path), width)
    segments_raw = await db.list_segments(recording_id)
    segments = [
        {
            "start_time": s["start_time"],
            "end_time": s["end_time"],
            "speaker_id": s.get("speaker_id"),
        }
        for s in segments_raw
    ]

    return {
        "recording_id": recording_id,
        "duration": rec.get("duration"),
        "peaks": peaks,
        "width": len(peaks),
        "segments": segments,
    }
