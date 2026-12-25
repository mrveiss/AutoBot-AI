# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Where media is decoded, and how a killed run's leftovers are told apart from work in progress (#23731).

Each decode directory holds a lock its process keeps for as long as it uses it. At startup only a directory with
this module's name prefix AND a lock file nobody holds is removed. Stored uploads and recordings are never put in one;
a copy made for decoding is, and a download still on its way into the store.
"""

import asyncio
import contextlib
import fcntl
import logging
import os
import shutil
import tempfile
from typing import Callable, Iterator

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
from autobot_shared.ssot_config import config

logger = get_logger(__name__)

_PREFIX = "autobot-decode-"
_LOCK_NAME = ".in-use"
_WORK_SUBDIR = "media-work"


def _default_root() -> str | None:
    """``media-work`` under the data directory, private; None, said once, when it cannot be had."""
    root = str((config.path.data_path / _WORK_SUBDIR).resolve())
    try:
        os.makedirs(root, mode=0o700, exist_ok=True)
        if os.access(root, os.W_OK | os.X_OK):
            return root
        reason = "not writable"
    except OSError as exc:
        reason = type(exc).__name__
    log_once(
        logger,
        logging.WARNING,
        "media-work-dir",
        "No media work directory under the data directory (%s): long media is decoded in the system temporary "
        "directory, which may be held in memory. Set AUTOBOT_MEDIA_WORK_DIR.",
        reason,
    )
    return None


def _work_root() -> str | None:
    """The media work directory, created; None for the system's temporary directory."""
    root = str(env("AUTOBOT_MEDIA_WORK_DIR") or "").strip()
    if not root:
        return _default_root()
    os.makedirs(root, mode=0o700, exist_ok=True)
    return root


def _take_lock(path: str) -> int:
    """A held lock in *path*; it gets its name only once held, so it is never seen free while in use."""
    unnamed = os.path.join(path, _LOCK_NAME + ".new")
    descriptor = os.open(unnamed, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(descriptor, fcntl.LOCK_EX)
    os.rename(unnamed, os.path.join(path, _LOCK_NAME))
    return descriptor


@contextlib.contextmanager
def decode_work_dir() -> Iterator[str]:
    """A temporary directory for decoding, removed on exit."""
    with tempfile.TemporaryDirectory(prefix=_PREFIX, dir=_work_root()) as path:
        descriptor = _take_lock(path)
        try:
            yield path
        finally:
            os.close(descriptor)


def _remove_if_abandoned(path: str) -> bool:
    try:
        descriptor = os.open(os.path.join(path, _LOCK_NAME), os.O_RDWR | os.O_NOFOLLOW)
    except OSError:
        return False  # no lock file: not one of ours, or one that is being made
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        shutil.rmtree(path, ignore_errors=True)
        return True
    except BlockingIOError:
        return False
    finally:
        os.close(descriptor)


def remove_abandoned_work_dirs() -> int:
    """Remove the decode directories of processes that ended without removing them. BLOCKING."""
    try:
        with os.scandir(_work_root() or tempfile.gettempdir()) as entries:
            found = [e.path for e in entries if e.name.startswith(_PREFIX) and e.is_dir(follow_symlinks=False)]
    except OSError as exc:
        logger.warning("Could not look for leftover decode directories: %s", exc)
        return 0
    removed = sum(_remove_if_abandoned(path) for path in found)
    if removed:
        logger.info("Removed %d leftover decode directories", removed)
    return removed


def _discard_written(write: asyncio.Future) -> None:
    if write.cancelled() or write.exception() is not None:
        return
    with contextlib.suppress(OSError):
        os.unlink(write.result())


async def write_file(write: Callable[[], str]) -> str:
    """The path *write* returns, run off the loop.

    A caller cancelled meanwhile cannot stop the thread, so the file it writes is removed once it is done.
    """
    work = asyncio.ensure_future(asyncio.to_thread(write))
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        work.add_done_callback(_discard_written)
        raise


def prepare_media_processing() -> None:
    """What a backend or worker does once at startup. BLOCKING."""
    if env("AUTOBOT_KB_AUDIO_MODEL_LOAD_SECONDS"):
        logger.warning(
            "AUTOBOT_KB_AUDIO_MODEL_LOAD_SECONDS is no longer read. AUTOBOT_WHISPER_LOAD_STALL_SECONDS replaces it "
            "and means something else: the time without download progress, not the whole load time (#23783)."
        )
    remove_abandoned_work_dirs()
