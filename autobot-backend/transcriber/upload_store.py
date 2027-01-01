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
from typing import Any, Awaitable, Callable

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


async def _name_and_insert(
    part: Path, dest: Path, insert: Callable[[str], Awaitable[int]], named: Callable[[str], Awaitable[bool]]
) -> int:
    """Give the whole file its name and its row, neither left without the other."""
    try:
        await asyncio.to_thread(os.replace, part, dest)
        return await insert(str(dest))
    except asyncio.CancelledError:  # a shutdown: the insert may have committed all the same
        part.unlink(missing_ok=True)  # first: a rename still in its thread then has nothing to move
        if not await _may_be_named(named, str(dest)):
            dest.unlink(missing_ok=True)
        raise
    except BaseException:
        part.unlink(missing_ok=True)
        dest.unlink(missing_ok=True)  # no row names it (GH#12310)
        raise


async def _keep(
    part: Path,
    dest: Path,
    insert: Callable[[str], Awaitable[int]],
    start: Callable[[int], Awaitable[None]],
    named: Callable[[str], Awaitable[bool]],
    check: Callable[[Path], None] | None = None,
    held: int | None = None,
) -> int:
    """Judge the whole file, give it its name and row, then *start* it. *held* is closed with the partial name gone."""
    try:
        if check:
            await _checked(check, part)
        recording_id = await _name_and_insert(part, dest, insert, named)
    finally:
        try:
            part.unlink(missing_ok=True)  # already gone once renamed
        finally:
            if held is not None:
                os.close(held)  # the lock: only after the partial name is gone
    await start(recording_id)  # here too: a cancelled request must not leave a recording that nobody queued
    return recording_id


def _retrieve(task: asyncio.Task) -> None:
    """Read the task's failure, which a cancelled request no longer does; an answer such as 415 is no failure."""
    failure = None if task.cancelled() else task.exception()
    if failure and not isinstance(failure, HTTPException):
        logger.warning("An upload was not completed: %s", type(failure).__name__)


async def _checked(check: Callable[[Path], None], part: Path) -> None:
    try:
        await asyncio.to_thread(check, part)
    except ContainerMismatchError as exc:
        raise HTTPException(415, refusal_message(exc.claimed, exc.content)) from exc
    except OSError as exc:  # not judged, so not refused
        logger.warning("An upload could not be checked: %s", type(exc).__name__)
        raise HTTPException(503, "The upload could not be checked; please try again") from exc


async def _receive(read: Callable[[int], Awaitable[bytes]], out: Any, max_bytes: int, chunk_bytes: int) -> None:
    """Stream *read* into *out*; 413 as soon as it passes *max_bytes* (GH#12331: whatever the proxy allows)."""
    total = 0
    while chunk := await read(chunk_bytes):
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(413, f"File exceeds maximum upload size of {max_bytes // (1024 * 1024)}MB")
        await out.write(chunk)
    await out.flush()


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
    the bytes are in, the check and all after it run to their end even when the request is cancelled (#24185).
    """
    part, keeping = part_path(dest), None
    try:
        async with aiofiles.open(part, "wb") as out:
            fcntl.flock(out.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)  # a start removes only partial files nobody holds
            await _receive(read, out, max_bytes, chunk_bytes)
            held = os.dup(out.fileno())  # keeps the lock when a cancelled request closes *out*
            keeping = asyncio.ensure_future(_keep(part, dest, insert, start, named, check, held))
            _keeping_tasks.add(keeping)
            keeping.add_done_callback(_keeping_tasks.discard)
            keeping.add_done_callback(_retrieve)
            await asyncio.wait({keeping})  # not shield: a cancelled waiter must not have the failure reported
            return keeping.result()
    finally:
        if keeping is None:  # GH#12417: refused, failed or disconnected while streaming
            part.unlink(missing_ok=True)
