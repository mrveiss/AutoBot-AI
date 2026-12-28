# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Puts the audio files no recording names before a person, at startup (#23906, #17038).

A request only asks. Nothing is removed here, it cannot approve itself, and one nobody reviews stays pending. While
one is pending no second is raised; files a person refused to remove are not listed again.
"""

from __future__ import annotations

import asyncio
import hashlib
import time

from autobot_shared.logging_manager import get_logger
from models.approval import ApprovalStatus
from services.kb_cleanup_proposals import create_proposal_or_none, standing_contexts
from services.transcriber_leftover_audio_action import (
    LEFTOVER_AUDIO_ACTION,
    file_state,
    register_leftover_audio_removal,
    stored_files,
)
from transcriber.leftover_references import ReferencesUnknown, referenced_names
from transcriber.upload_security import get_upload_base_dir

logger = get_logger(__name__)

REQUESTED_BY = "transcriber-leftover-audio"
#: One request lists at most this many; the rest are listed once it is decided.
_MAX_LISTED = 200

# Registered at import: the handler must be in place before any approve() can reach a request this module raised.
register_leftover_audio_removal()


def find_leftover_audio() -> list[tuple[str, int, float]]:
    """``(name, bytes, modified)`` of the old stored files no database names. BLOCKING.

    Raises :class:`ReferencesUnknown` when what is named cannot be told.
    """
    upload_dir = get_upload_base_dir()
    names = stored_files(upload_dir)
    if not names:
        return []
    named = referenced_names()  # once: startup waits for this scan
    found = []
    for name in names:
        if name.rsplit("/", 1)[-1] in named:
            continue
        reason, info = file_state(upload_dir / name)
        if reason is None:
            found.append((name, info.st_size, info.st_mtime))
    return sorted(found)


def _description(files: list[tuple[str, int, float]]) -> str:
    total = sum(size for _, size, _ in files)
    lines = [
        f"{name}  {size} bytes  {time.strftime('%Y-%m-%d', time.gmtime(changed))}" for name, size, changed in files
    ]
    return (
        f"{len(files)} audio files ({total} bytes) in the transcriber's upload directory are named by no recording. "
        "Deleting a project used to leave them there. Approving removes them; each is checked again first. "
        "If the transcriber's database was replaced or emptied lately, check that they are not wanted.\n\n"
        + "\n".join(lines)
    )


async def _raise_request(db_session, files: list[tuple[str, int, float]]) -> str | None:
    """The new request's id; None when one is pending, or every file was refused before."""
    from services.approval_gate_service import ApprovalGateService

    async def listed(*statuses: str) -> list[dict]:
        return await standing_contexts(db_session, REQUESTED_BY, LEFTOVER_AUDIO_ACTION, statuses=statuses)

    if await listed(ApprovalStatus.PENDING.value):
        return None
    refused = await listed(ApprovalStatus.REJECTED.value, ApprovalStatus.REVISION_REQUESTED.value)
    denied = {name for context in refused for name in context.get("files", [])}
    files = [entry for entry in files if entry[0] not in denied][:_MAX_LISTED]
    if not files:
        return None
    names = [name for name, _, _ in files]
    approval = await create_proposal_or_none(
        db_session,
        ApprovalGateService(db_session),
        requested_by=REQUESTED_BY,
        title=f"Remove {len(names)} leftover transcriber audio files",
        description=_description(files),
        context={
            "action": LEFTOVER_AUDIO_ACTION,
            "set": hashlib.sha256("\n".join(names).encode("utf-8")).hexdigest(),
            "files": names,
        },
    )
    return str(approval.id) if approval else None


async def propose_leftover_audio() -> str | None:
    """Raise a request when old audio files are named by nothing; returns its id, or None when none was raised."""
    try:
        files = await asyncio.to_thread(find_leftover_audio)
    except ReferencesUnknown as exc:
        logger.warning("No leftover transcriber audio is listed: %s", exc)
        return None
    if not files:
        return None
    from user_management.database import get_async_session_factory

    async with get_async_session_factory()() as session:
        gate_id = await _raise_request(session, files)
    if gate_id:
        logger.warning("Proposed removal of leftover transcriber audio (approval %s, #23906)", gate_id)
    return gate_id
