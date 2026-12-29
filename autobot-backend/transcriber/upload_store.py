# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Store one uploaded recording so that a cancelled or killed upload leaves no file that no row names (#23906).

The bytes go to a hidden partial file that is held locked: a killed worker leaves it for the next start to remove,
and nothing that removes recordings' audio knows it. The rename to its own name and the row's insert then run to
their end even when the request is cancelled, so there is either a row naming the file or no file.
"""

import asyncio
import fcntl
import os
from pathlib import Path
from typing import Awaitable, Callable

import aiofiles
from fastapi import HTTPException

from autobot_shared.logging_manager import get_logger
from media.audio.container import ContainerMismatchError, refusal_message
from transcriber.handover_run import part_path

logger = get_logger(__name__)

#: Held so that a task whose request was cancelled is not collected before it ends.
_keeping_tasks: set[asyncio.Task] = set()
#: How long a shutdown waits for uploads being stored; what is left is logged.
_FINISH_WAIT_SECONDS = 15.0


async def finish_uploads() -> None:
    """Wait for the uploads whose bytes are all in; called at shutdown, before the database they write to closes."""
    if not _keeping_tasks:
        return
    _, unfinished = await asyncio.wait(set(_keeping_tasks), timeout=_FINISH_WAIT_SECONDS)
    if unfinished:
        logger.error("%d uploads were still being stored when the wait at shutdown ended", len(unfinished))


async def _may_be_named(named: Callable[[str], Awaitable[bool]], path: str) -> bool:
    """Whether a row names *path*; True when that cannot be told, and the leftover listing finds it later."""
    try:
        return await named(path)
    except BaseException:  # the cancellation being handled is raised by the caller
        return True


async def _keep(
    part: Path,
    dest: Path,
    insert: Callable[[str], Awaitable[int]],
    start: Callable[[int], Awaitable[None]],
    named: Callable[[str], Awaitable[bool]],
    check: Callable[[Path], None] | None = None,
) -> int:
    """*check* the whole file, then give it its name and its row, neither left without the other, and *start* it."""
    try:
        if check:
            await _checked(check, part)
        await asyncio.to_thread(os.replace, part, dest)
        recording_id = await insert(str(dest))
    except asyncio.CancelledError:  # a shutdown: the insert may have committed all the same
        part.unlink(missing_ok=True)
        if not await _may_be_named(named, str(dest)):
            dest.unlink(missing_ok=True)
        raise
    except BaseException:
        part.unlink(missing_ok=True)
        dest.unlink(missing_ok=True)  # no row names it (GH#12310)
        raise
    await start(recording_id)  # here too: a cancelled request must not leave a recording that nobody queued
    return recording_id


def _retrieve(task: asyncio.Task) -> None:
    """A cancelled request no longer awaits the task; its failure has been cleaned up after already."""
    if not task.cancelled() and (failure := task.exception()):
        logger.warning("An upload was not completed: %s", type(failure).__name__)


async def _checked(check: Callable[[Path], None], part: Path) -> None:
    try:
        await asyncio.to_thread(check, part)
    except ContainerMismatchError as exc:
        raise HTTPException(415, refusal_message(exc.claimed, exc.content)) from exc
    except OSError as exc:  # not judged, so not refused
        logger.warning("An upload could not be checked: %s", type(exc).__name__)
        raise HTTPException(503, "The upload could not be checked; please try again") from exc


async def store_upload(
    read: Callable[[int], Awaitable[bytes]],
    dest: Path,
    insert: Callable[[str], Awaitable[int]],
    start: Callable[[int], Awaitable[None]],
    *,
    named: Callable[[str], Awaitable[bool]],
    max_bytes: int,
    chunk_bytes: int,
    check: Callable[[Path], None] | None = None,
) -> int:
    """Stream *read* into *dest* and add its row with *insert*, then *start* it; returns the row's id.

    *named* says whether a row names a path; it decides what stays when the insert is cancelled.

    413 over *max_bytes*; 415 when *check* refuses the whole file, before it has its name (#17993). Once
    the bytes are in, all of it runs to its end even when the request is cancelled.
    """
    part, keeping, total = part_path(dest), None, 0
    try:
        async with aiofiles.open(part, "wb") as out:
            fcntl.flock(out.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)  # a start removes only partial files nobody holds
            # GH#12331: the size is checked as it streams, whatever the proxy allows.
            while chunk := await read(chunk_bytes):
                total += len(chunk)
                if total > max_bytes:
                    raise HTTPException(413, f"File exceeds maximum upload size of {max_bytes // (1024 * 1024)}MB")
                await out.write(chunk)
            await out.flush()
            held = os.dup(out.fileno())  # the lock lasts as long as the task, also when the request ends before it
            keeping = asyncio.ensure_future(_keep(part, dest, insert, start, named, check))
            keeping.add_done_callback(lambda _task: os.close(held))
            _keeping_tasks.add(keeping)
            keeping.add_done_callback(_keeping_tasks.discard)
            keeping.add_done_callback(_retrieve)
            return await asyncio.shield(keeping)
    finally:
        if keeping is None:  # GH#12417: refused, failed or disconnected while streaming
            part.unlink(missing_ok=True)
