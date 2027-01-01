# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What an entry may say about the file of its backup (#24375).

An entry is ``completed`` only when its file is on the server and is the file the node had. Entries from before that
rule can be ``completed`` without one: when the copy failed they recorded the path on the node, which for Redis is its
live data file. They are not changed; :func:`file_on_server` tells them apart, and they say so when they are
listed, checked or restored. An old entry whose damaged file was recorded with its own checksum can't be recognised by
anything.
"""

from __future__ import annotations

import asyncio
import functools
import os
import re
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Dict, List, Tuple

from autobot_shared.logging_manager import get_logger
from autobot_shared.security.redaction import safe_log_text
from services.backup_checksum import backup_file_checksum
from status_enums import BackupStatus

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from models.database import Backup
    from models.schemas import BackupResponse

logger = get_logger(__name__)

BACKUP_NOT_ON_SERVER = "The file of this backup is not on the server"
BACKUP_UNREADABLE = "The file of this backup is missing or cannot be read"

_ERROR_MAX_CHARS = 500
#: ``user@host`` in the output of ssh and scp: the entry names its node already, and the page shows the reason.
_LOGIN = re.compile(r"[^\s@]+@[^\s:]+")


def shown_output(output: str) -> str:
    """What a command on a node said, as the page and the log may show it."""
    return safe_log_text(_LOGIN.sub("the node", output.strip())) or "no reason was given"


# --- recording the outcome ---------------------------------------------------


async def fail_backup(db: "AsyncSession", backup: "Backup", error: str) -> Tuple[bool, str]:
    """Mark *backup* as failed with *error*; (False, *error*)."""
    backup.status = BackupStatus.FAILED.value
    backup.error = error[:_ERROR_MAX_CHARS]
    backup.completed_at = datetime.now(timezone.utc)
    await db.commit()
    logger.error("Backup %s failed: %s", backup.backup_id, error)
    return False, error


async def record_copied_backup(
    db: "AsyncSession",
    backup: "Backup",
    copied: Tuple[bool, Path, str],
    original: str | None,
    ask_node: Callable[[], Awaitable[Tuple[int, str | None]]],
) -> Tuple[bool, str]:
    """Mark *backup* completed when its copy arrived and equals the file on the node, else failed with the reason.

    *copied* is (success, path on the server, output of the copy); *original* the checksum the node gave before the
    copy, and *ask_node* asks it for (size, checksum) once more. A file that arrived but is refused stays, under the
    failed entry, so that deleting the entry removes it; its checksum is not recorded.
    """
    path = copied[1]
    reason, checksum = await _judge_copy(copied, original, ask_node)
    if await asyncio.to_thread(os.path.isfile, path):
        backup.backup_path = str(path)
        backup.size_bytes = (await asyncio.to_thread(path.stat)).st_size
    if reason:
        return await fail_backup(db, backup, reason)

    backup.status = BackupStatus.COMPLETED.value
    backup.checksum = checksum
    backup.completed_at = datetime.now(timezone.utc)
    await db.commit()
    logger.info("Backup %s completed: %s bytes, checksum=%s", backup.backup_id, backup.size_bytes, checksum)
    return True, "Backup completed successfully"


async def _judge_copy(
    copied: Tuple[bool, Path, str], original: str | None, ask_node: Callable[[], Awaitable[Tuple[int, str | None]]]
) -> Tuple[str | None, str | None]:
    """(why the copy is no backup, its checksum); the reason is None for a good copy.

    Redis may save between the first checksum and the copy, which puts a new file in the old one's place. The copy is
    then that new file, so the node is asked a second time before it counts as damaged.
    """
    arrived, path, output = copied
    if not arrived:
        return f"The copy to the server failed: {shown_output(output)}", None
    checksum = await backup_file_checksum(path)
    if checksum is None:
        return "The copy on the server cannot be read", None
    if checksum == original:
        return None, checksum
    _, now = await ask_node()
    if checksum == now:
        return None, checksum
    if not (original or now):
        return "The copy on the server could not be compared: the node gave no checksum of its file", None
    return "The copy on the server differs from the file on the node (checksum mismatch)", None


# --- removing the file -------------------------------------------------------


async def remove_server_file(path: Path) -> None:
    """Remove *path* in a worker thread; a file that can't be removed is logged and left.

    A thread can't be stopped. A cancel is therefore passed on only once the thread has ended, so that a caller
    that holds the backup (``removing``) keeps holding it for as long as its file is being removed.
    """
    # Not to_thread: that is a task, which a shutdown that cancels every task ends while its thread still runs.
    work = asyncio.get_running_loop().run_in_executor(None, functools.partial(path.unlink, missing_ok=True))
    cancelled = None
    while not work.done():
        try:
            await asyncio.wait([work])
        except asyncio.CancelledError as exc:
            cancelled = exc
    failed = work.exception()
    if isinstance(failed, OSError):
        logger.warning("Could not remove backup file %s: %s", path, failed)
    if cancelled:
        raise cancelled
    if failed and not isinstance(failed, OSError):
        raise failed


# --- reading an entry --------------------------------------------------------


def file_on_server(entry: "Backup | BackupResponse", storage_dir: Path) -> Path | None:
    """Where the server keeps the file of *entry*, or None when the path it records is one on the node.

    Storage was another directory before #13307, and ``SLM_BACKUP_DIR`` can be changed, so a file outside
    *storage_dir* may be the server's own too. Its name tells: the server starts each with the backup's id, while
    a node's path is Redis's own data file or ``slm-pg-<id>``. The file itself may be gone; the caller looks.
    """
    path = Path(entry.backup_path or "")
    return path if path.is_relative_to(storage_dir) or path.name.startswith(f"{entry.backup_id}_") else None


async def missing_file_reason(entry: "Backup | BackupResponse") -> str | None:
    """What to say about a completed entry without a file on the server; None when the file is there."""
    from services.backup import BACKUP_STORAGE_DIR  # it imports this module

    path = file_on_server(entry, BACKUP_STORAGE_DIR)
    if path is not None and await asyncio.to_thread(os.path.isfile, path):
        return None
    return BACKUP_NOT_ON_SERVER


async def mark_missing_files(answers: "List[BackupResponse]") -> "List[BackupResponse]":
    """Give each completed entry without a file on the server the reason as its ``error``, in the answer only."""
    for answer in answers:
        if answer.status == BackupStatus.COMPLETED.value and not answer.error:
            answer.error = await missing_file_reason(answer)
    return answers


async def check_stored_backup(backup: "Backup", storage_dir: Path) -> Dict:
    """Compare the file with the recorded checksum; ``valid`` is True only when both are there and equal."""
    answer = {"valid": False, "backup_id": backup.backup_id}
    path = file_on_server(backup, storage_dir)
    if path is None:
        return {**answer, "error": BACKUP_NOT_ON_SERVER}
    checksum = await backup_file_checksum(path)
    if checksum is None:
        return {**answer, "error": BACKUP_UNREADABLE}
    if not backup.checksum:
        return {**answer, "checksum": checksum, "error": "No stored checksum to verify against"}
    if checksum != backup.checksum:
        return {
            **answer,
            "expected_checksum": backup.checksum,
            "actual_checksum": checksum,
            "error": "Checksum mismatch - backup may be corrupted",
        }
    return {
        **answer,
        "valid": True,
        "checksum": checksum,
        "size_bytes": backup.size_bytes,
        "message": "Backup integrity verified",
    }
