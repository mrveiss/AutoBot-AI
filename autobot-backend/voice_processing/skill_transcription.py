# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One file of the file manager, transcribed for the person who called the voice transcription skill (#14483).

The file is one the file manager would let that person download. A clip goes through
``media.audio.pipeline.transcribe_file``, so to the recogniser the administrator chose; a long recording
becomes the transcriber's background recording (#23731). Nothing recognised is logged.

Every file opened here is written to the audit trail.

The audio and transcriber packages are imported inside the functions: they pull the decode and speech stacks.
"""

import asyncio
import os
import re
from pathlib import Path
from typing import Any, BinaryIO

from fastapi import HTTPException, UploadFile

from autobot_shared.logging_manager import get_logger
from autobot_shared.security.path_validator import validate_path
from autobot_shared.security.safe_open import open_under_root
from skills.caller import SkillCaller, current_skill_caller

logger = get_logger(__name__)

#: The fixed texts of the refusals this module words itself.
_REFUSALS = {
    "no_caller": "Transcription needs a signed-in caller. Call the skill through its execute route.",
    "not_permitted": "You may not read files of the file manager.",
    "language_not_understood": "Give the language as a code such as en or lv, or leave it out.",
    "not_configured": "Speech recognition is not configured. An administrator chooses the recogniser on the SLM.",
    "file_not_found": "No such file among the files you may read.",
    "unsupported_type": "This file name or type is not accepted as audio or video.",
    "too_large": "The file is larger than the audio upload limit.",
    "not_audio": "The file's content is not audio or video of the type its name says, or cannot be decoded.",
    "empty_file": "The file is empty.",
    "no_background_store": "This recording is too long to answer directly and the transcriber store is not open.",
    "unavailable": "Speech recognition is not available right now.",
    "engine_not_responding": "Speech recognition is not responding; a restart may be needed.",
}
_READ_REFUSALS = {400: "unsupported_type", 413: "too_large", 415: "not_audio"}
_LANGUAGE_CODE = re.compile(r"[a-z]{2,3}")


class _Refused(Exception):
    """Nothing was transcribed; ``answer`` is what the caller is told."""

    def __init__(self, code: str, error: str = "", **extra: Any) -> None:
        super().__init__(code)
        self.answer = {"success": False, "code": code, "error": error or _REFUSALS[code], **extra}


def _language_of(value: object) -> str:
    """The caller's language as a bare code; "" when none was named."""
    if value is None or value == "":
        return ""
    code = value.strip().split("-")[0].lower() if isinstance(value, str) else ""
    if code == "auto":
        return ""
    if not _LANGUAGE_CODE.fullmatch(code):
        raise _Refused("language_not_understood")
    return code


async def _require_allowed(caller: SkillCaller) -> None:
    """The file manager's own rule for reading a file's content, then a configured recogniser."""
    from auth_middleware import get_auth_middleware
    from voice_processing import by_choice

    allowed, _user = await get_auth_middleware().check_file_permissions(caller.request, "download")
    if not allowed:
        raise _Refused("not_permitted")
    await by_choice.chosen_provider()  # refuses "not configured" before anything is read


def _open_shared_file(file_path: str) -> tuple[BinaryIO, str]:
    """The file open and its real name; only a regular file inside the file manager's root. BLOCKING.

    A file that is missing, outside the root or reached by a link that leaves it is refused alike.
    """
    from api.files import sandbox_root

    root = os.path.realpath(sandbox_root())
    try:
        found = validate_path(os.path.join(root, file_path), [root], must_exist=True)
        descriptor, _parts = open_under_root(root, found.relative_to(root).parts, follow_links=False)
    except (ValueError, OSError):
        raise _Refused("file_not_found") from None
    return os.fdopen(descriptor, "rb"), found.name


def _audit_read(caller: SkillCaller, file_path: str, name: str) -> None:
    """Record who had which file read for transcription, as a download is recorded; never what was said."""
    from dependencies import provide_security_layer

    details = {
        "path": file_path,
        "filename": name,
        "user_role": caller.user.get("role", "unknown"),
        "ip": caller.request.client.host if caller.request.client else "unknown",
    }
    user = caller.user.get("username", "unknown")
    provide_security_layer(caller.request).audit_log("file.transcribe", user, "success", details)


async def _read(caller: SkillCaller, file_path: str) -> tuple[bytes, str]:
    """The file's bytes and name, under the type gate and byte cap of an audio upload."""
    from media.audio.upload_limits import read_capped_audio

    handle, name = await asyncio.to_thread(_open_shared_file, file_path)
    with handle:
        try:
            _audit_read(caller, file_path, name)  # 503 without a security layer: nothing is read unrecorded
            data = await read_capped_audio(UploadFile(file=handle, filename=name))
        except HTTPException as exc:
            raise _Refused(_READ_REFUSALS.get(exc.status_code, "unavailable")) from None
    if not data:
        raise _Refused("empty_file")
    return data, name


def _queued(recording_id: int) -> dict:
    base = f"/api/transcriber/recordings/{recording_id}"
    return {
        "success": True,
        "status": "queued",
        "recording_id": recording_id,
        "follow": {"recording": base, "progress": f"{base}/progress", "transcript": f"{base}/transcript"},
        "message": "The recording is long: it is transcribed in the background. There is no text yet.",
    }


async def _hand_over(caller: SkillCaller, data: bytes, name: str, language: str) -> dict | None:
    """The background recording for a long one; None for a clip."""
    from media.audio.long_upload import is_long_upload
    from transcriber.handover import queue_if_long

    try:
        recording_id = await queue_if_long(caller.request, caller.user, data, name, language=language)
    except HTTPException as exc:
        detail = exc.detail
        if isinstance(detail, dict):  # saved, but not sent to the worker
            saved = {"recording_id": detail["recording_id"]}
            error = f"{detail['message']} Recording {detail['recording_id']}."
            raise _Refused(detail["code"], error, **saved) from None
        raise _Refused("not_taken", str(detail)) from None
    if recording_id is not None:
        return _queued(recording_id)
    if await is_long_upload(data):
        raise _Refused("no_background_store")
    return None


async def _transcribe_clip(data: bytes, name: str, language: str) -> dict:
    """The text of a short recording, from a private copy of the bytes that were checked."""
    from media.audio.disk_reserve import require_disk_reserve
    from media.audio.pipeline import transcribe_file
    from media.audio.work_dir import decode_work_dir
    from transcriber.handover_run import HEAD_BYTES, stored_suffix

    with decode_work_dir() as work_dir:
        require_disk_reserve(work_dir, len(data))
        copy = Path(work_dir) / f"speech{stored_suffix(data[:HEAD_BYTES], name)}"
        await asyncio.to_thread(copy.write_bytes, data)
        text = await transcribe_file(str(copy), language=language)
    if text is None:
        raise _Refused("unavailable")
    message = "Transcribed." if text else "No speech was recognised."
    return {"success": True, "status": "complete", "text": text, "language": language, "message": message}


async def _recognise(caller: SkillCaller, file_path: str, language: str) -> dict:
    """Read the file and answer it; every failure of the audio stack becomes a fixed refusal."""
    from media.audio.chunked_transcription import SpeechModelNotLoadedError
    from media.audio.decode import UndecodableAudioError
    from media.audio.disk_reserve import MediaLimitError
    from media.audio.pipeline import TranscriptionEngineHung

    try:
        data, name = await _read(caller, file_path)
        return await _hand_over(caller, data, name, language) or await _transcribe_clip(data, name, language)
    except UndecodableAudioError:
        raise _Refused("not_audio") from None
    except MediaLimitError as exc:
        raise _Refused("media_limit", exc.user_message) from None
    except TranscriptionEngineHung:
        raise _Refused("engine_not_responding") from None
    except (asyncio.TimeoutError, SpeechModelNotLoadedError):
        raise _Refused("unavailable") from None


async def transcribe_for_caller(file_path: str, language: object = None) -> dict:
    """The skill's answer for *file_path*; fills the ``skill.transcribe_file`` connection point."""
    from voice_processing import by_choice

    caller = current_skill_caller()
    try:
        if caller is None:
            raise _Refused("no_caller")
        code = _language_of(language)
        await _require_allowed(caller)
        return await _recognise(caller, file_path, code)
    except _Refused as refused:
        answer = refused.answer
    except by_choice.RecognitionRefused as exc:
        unset = exc.detail == by_choice.NOT_CONFIGURED_DETAIL
        answer = _Refused("not_configured" if unset else "recognition_refused", "" if unset else exc.detail).answer
    logger.info("A skill transcription was refused: %s", answer["code"])
    return answer
