# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Worktree-directory scanning and guard-file helpers for ``services.task_workspace`` (#23235).

Split out so ``task_workspace`` keeps every function at 30 lines and the module under the file-size cap.
Nothing here calls ``run_git`` or any name the task-workspace tests patch: the git-calling code, the
guard-context ``_lock_file`` flock and the allocation/eviction entry points stay in ``task_workspace`` so those patches
keep resolving at call time. These helpers only read workspace directories and metadata files.
"""

import fcntl
import json
import os
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from typing import Iterator

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

META_FILENAME = ".workspace-meta.json"
ACTIVE_LOCK_FILENAME = ".active-lock"
TASK_DIR_PREFIX = "task-"


def iter_task_dirs(workspace_base: Path) -> Iterator[Path]:
    """Yield the ``task-*`` directories directly under *workspace_base*."""
    for entry in workspace_base.iterdir():
        if entry.is_dir() and entry.name.startswith(TASK_DIR_PREFIX):
            yield entry


def entry_age_ts(entry: Path) -> float:
    """Creation timestamp from the workspace metadata; the directory mtime when it is absent or corrupt."""
    meta_file = entry / META_FILENAME
    if meta_file.exists():
        try:
            with meta_file.open() as fh:
                meta = json.load(fh)
            return datetime.fromisoformat(meta["created_at"]).timestamp()
        except (json.JSONDecodeError, KeyError, ValueError):
            pass
    return entry.stat().st_mtime


def scan_agent_workspaces(workspace_base: Path, agent_id: str) -> tuple[int, list[tuple[float, str]]]:
    """Count *agent_id*'s workspaces and list the evictable ones as ``(created_ts, task_id)``.

    Every worktree counts toward the limit, but one with an active-lock file is in use by a running
    subprocess and is never a candidate (GH#6471 follow-up: MVA-1154).
    """
    total_count = 0
    candidates: list[tuple[float, str]] = []
    for entry in iter_task_dirs(workspace_base):
        meta_file = entry / META_FILENAME
        if not meta_file.exists():
            continue
        try:
            with meta_file.open() as fh:
                meta = json.load(fh)
            if meta.get("agent_id") != agent_id:
                continue
            total_count += 1
            if (entry / ACTIVE_LOCK_FILENAME).exists():
                continue  # count but do not add to eviction candidates
            ts = datetime.fromisoformat(meta["created_at"]).timestamp()
            candidates.append((ts, entry.name[len(TASK_DIR_PREFIX) :]))
        except (json.JSONDecodeError, KeyError, ValueError):
            pass
    return total_count, candidates


def remove_alloc_lock(workspace_base: Path, task_id: str) -> None:
    """Delete the task's creation guard file unless an allocation holds it (the non-blocking flock fails)."""
    lock = workspace_base / f".alloc-{task_id}.lock"
    try:
        fd = os.open(str(lock), os.O_RDWR)
    except FileNotFoundError:
        return
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            logger.debug("Allocation guard %s is held: left in place", lock)
            return
        with suppress(FileNotFoundError):
            if os.stat(str(lock)).st_ino == os.fstat(fd).st_ino:  # else a replacement guard: an allocation's, kept
                lock.unlink(missing_ok=True)
    finally:
        os.close(fd)
