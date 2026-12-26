# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Removes audio files no recording names, only behind an approved request (#23906, #17038).

Project deletes before #23884 removed the rows and left the files. ``transcriber/leftover_audio_proposal.py`` lists
them in an approval-gate request whose context names this action and the FILE NAMES, never a path::

    {"action": "transcriber_leftover_audio_remove", "set": "<digest>", "files": ["<name>", ...]}

Approving it runs :func:`execute_leftover_audio_removal`, which looks at every file again before it removes it:
still in the upload directory (or a user's ``recordings`` folder in it) under a name the transcriber gives, a
regular file reached through no link, unchanged for the minimum age, and named by no transcriber database on the
host (``transcriber/leftover_references.py``). The outcome lands as a comment on the approval and as
a durable audit entry. No path is logged.
"""

from __future__ import annotations

import asyncio
import os
import re
import stat
import time
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING

from autobot_shared.async_compat import finish_through_cancel
from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_constants import SecurityConstants
from services.approval_execution import register_post_approval_action
from services.audit.taxonomy import AuditAction
from services.kb_cleanup_proposals import record_cleanup_outcome
from transcriber.leftover_references import ReferencesUnknown, referenced_names
from transcriber.upload_security import get_upload_base_dir

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from models.approval import Approval

logger = get_logger(__name__)

#: The ``context["action"]`` value a proposal names to route here.
LEFTOVER_AUDIO_ACTION = "transcriber_leftover_audio_remove"

#: The production module that PROPOSES this action (#17315).
PROPOSED_BY = "transcriber.leftover_audio_proposal"

#: The names uploads were ever stored under: a uuid, plain or hyphenated, and an audio suffix.
_STORED_NAME = re.compile(r"(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})(\.\w+)")
#: The first release stored each user's uploads in a folder of their own.
_USER_FOLDER = re.compile(r"user_\d+")
_USER_SUBFOLDER = "recordings"


def is_stored_name(name: str) -> bool:
    found = _STORED_NAME.fullmatch(name)
    return bool(found) and found.group(1) in SecurityConstants.ALLOWED_AUDIO_EXTENSIONS


def _is_real_dir(path: Path) -> bool:
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def stored_files(upload_dir: Path) -> list[str]:
    """Names, relative to *upload_dir*, of the stored files in it and in users' folders; no link is followed."""
    found = []
    for entry in upload_dir.iterdir():
        if is_stored_name(entry.name):
            found.append(entry.name)
        elif _USER_FOLDER.fullmatch(entry.name) and _is_real_dir(entry) and _is_real_dir(entry / _USER_SUBFOLDER):
            inner = entry / _USER_SUBFOLDER
            found += [f"{entry.name}/{_USER_SUBFOLDER}/{p.name}" for p in inner.iterdir() if is_stored_name(p.name)]
    return found


def _listed_path(upload_dir: Path, name: str) -> Path | None:
    """Where *name* points, when it is a name :func:`stored_files` can give and no folder of it is a link."""
    parts = name.split("/")
    if not is_stored_name(parts[-1]):
        return None
    if len(parts) == 1:
        return upload_dir / name
    if len(parts) != 3 or not _USER_FOLDER.fullmatch(parts[0]) or parts[1] != _USER_SUBFOLDER:
        return None
    folder = upload_dir / parts[0]
    return folder / parts[1] / parts[2] if _is_real_dir(folder) and _is_real_dir(folder / parts[1]) else None


def file_state(path: Path) -> tuple[str | None, os.stat_result | None]:
    """``(why it must be left, its stat)``; no reason when it is an old enough regular file. BLOCKING."""
    try:
        found = os.lstat(path)
    except FileNotFoundError:
        return "it is gone", None
    except OSError as exc:
        return type(exc).__name__, None
    if not stat.S_ISREG(found.st_mode):
        return "it is not a regular file", found
    min_age = float(env("AUTOBOT_TRANSCRIBER_LEFTOVER_MIN_AGE_SECONDS"))
    if time.time() - max(found.st_mtime, found.st_ctime) < min_age:  # a rename into place changes ctime only
        return "it was changed recently", found
    return None, found


def _remove_one(upload_dir: Path, name: str) -> str | None:
    """Remove the leftover *name*; else why it was left. A name, not a path: nothing outside can be asked for."""
    path = _listed_path(upload_dir, name)
    if path is None:
        return "it is not a stored audio name"
    if path.name in referenced_names():  # read again for each file, right before it goes
        return "it is referenced again"
    reason, _ = file_state(path)
    if reason:
        return reason
    try:
        path.unlink()
    except OSError as exc:
        logger.warning("Leftover audio %s was not removed: %s", path.name, type(exc).__name__)
        return "it could not be removed"
    return None


def _remove_all(names: list[str]) -> Counter:
    """How many files were removed (key ``None``) and how many were left, by reason. BLOCKING."""
    upload_dir = get_upload_base_dir()
    counts: Counter = Counter()
    for name in names:
        try:
            counts[_remove_one(upload_dir, name)] += 1
        except ReferencesUnknown as exc:
            counts[str(exc)] += 1
    return counts


async def execute_leftover_audio_removal(approval: "Approval", session: "AsyncSession") -> None:
    """Remove the leftovers an approved gate listed, each checked again, and record what happened."""
    names = (approval.context or {}).get("files")
    if not isinstance(names, list) or not names:
        # #17141: raise, so the dispatcher records the failure durably.
        raise ValueError(f"approval {approval.id} lists no files in its action context")
    # A cancel waits for both: files that are gone must not be left without a record of it.
    await finish_through_cancel(
        _remove_and_record(approval, session, [str(name) for name in names]), name="Leftover audio removal"
    )


async def _remove_and_record(approval: "Approval", session: "AsyncSession", names: list[str]) -> None:
    counts = await asyncio.to_thread(_remove_all, names)
    removed = counts.pop(None, 0)
    failed = sum(n for why, n in counts.items() if why == "it could not be removed" or "database" in why)
    left = "; ".join(f"{count} left because {reason}" for reason, count in sorted(counts.items()))
    await record_cleanup_outcome(
        approval,
        session,
        operation=AuditAction.TRANSCRIBER_LEFTOVER_AUDIO_REMOVE.value,
        done=not failed,
        partial=bool(failed and removed),
        resource="transcriber_uploads",
        summary=f"Removal of {len(names)} leftover audio files",
        reason=f"{removed} removed" + (f"; {left}" if left else ""),
    )


def register_leftover_audio_removal() -> None:
    """Idempotent. Server-only and admin-only: the names are the proposer's to list, never a caller's."""
    register_post_approval_action(
        LEFTOVER_AUDIO_ACTION,
        execute_leftover_audio_removal,
        proposed_by=PROPOSED_BY,
        server_only=True,
        admin_only=True,
    )
