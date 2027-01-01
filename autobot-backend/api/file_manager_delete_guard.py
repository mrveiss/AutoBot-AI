# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""When a folder of the file managers may be deleted (#15777, #24526).

There is no undo, so a folder with content needs ``recursive``, and one whose uncommitted work would be lost,
or cannot be read, needs ``force`` as well. A folder in no git repository needs only ``recursive``, and an
empty one needs nothing.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
from pathlib import Path

from fastapi import HTTPException

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.git_probe import communicate_git, git_verb, start_git
from utils.io_executor import run_in_file_executor

#: Stable codes of the refusals: ``detail.code`` of the response.
FOLDER_NOT_EMPTY = "folder_not_empty"
UNCOMMITTED_WORK = "uncommitted_work"
UNCOMMITTED_WORK_UNKNOWN = "uncommitted_work_unknown"

#: Clamped: at 0 git could never answer, and every folder in a repository would need ``force``.
_GIT_STATUS_TIMEOUT_SECONDS = env_int_clamped("AUTOBOT_SANDBOX_GIT_STATUS_TIMEOUT_SECONDS", 10, min_v=1)


def entry_count(folder: Path) -> int:
    """Number of direct children of *folder*."""
    with os.scandir(folder) as entries:
        return sum(1 for _ in entries)


def _enclosing_work_tree(root: Path, folder: Path) -> Path | None:
    """The nearest git work tree at or above *folder*; a checkout that holds *root* itself does not count."""
    for candidate in (folder, *folder.parents):
        if (candidate / ".git").exists():
            return candidate
        if candidate == root:
            break
    return None


def _work_trees(root: Path, folder: Path) -> list[tuple[Path, Path]]:
    """Each git work tree *folder* lies in or holds, with the part of it that would be deleted."""
    enclosing = _enclosing_work_tree(root, folder)
    found = [(enclosing, folder)] if enclosing else []
    for current, folders, files in os.walk(folder):
        if ".git" in folders or ".git" in files:
            if Path(current) != enclosing:
                found.append((Path(current), Path(current)))
        if ".git" in folders:
            folders.remove(".git")
    return found


async def _git(*argv: str) -> str | None:
    """Output of a read-only git command; ``None`` when git fails or does not answer in time."""
    try:
        proc = await start_git(*argv, stderr=asyncio.subprocess.DEVNULL)
        stdout, _ = await communicate_git(proc, git_verb(argv), timeout=_GIT_STATUS_TIMEOUT_SECONDS)
    except (OSError, asyncio.TimeoutError):
        return None
    return stdout.decode("utf-8", errors="replace") if proc.returncode == 0 else None


def _fill_probe_dir(probe: Path, index: Path, objects: Path, head: str) -> bool:
    """Make *probe* a git directory with this commit, index and object store; False when one cannot be read."""
    try:
        (probe / "refs").mkdir()
        (probe / "objects" / "info").mkdir(parents=True)
        (probe / "objects" / "info" / "alternates").write_text(f"{objects}\n", encoding="utf-8")
        (probe / "HEAD").write_text(f"{head}\n", encoding="utf-8")
        shutil.copy2(index, probe / "index")  # with its time: git compares it with the times of the files
    except OSError:
        return False
    return True


async def _uncommitted_changes(work_tree: Path, folder: Path) -> int | None:
    """Number of uncommitted changes under *folder*; ``None`` when git cannot tell.

    The status is read through a git directory of our own, so no setting of the repository has a say in the answer.
    """
    parts = await _git(
        f"--git-dir={work_tree / '.git'}", "rev-parse", "--git-path", "index", "--git-path", "objects", "HEAD"
    )
    lines = (parts or "").splitlines()
    if len(lines) != 3:
        return None
    with tempfile.TemporaryDirectory(prefix="file-manager-git-") as scratch:
        probe = Path(scratch)
        if not await run_in_file_executor(_fill_probe_dir, probe, Path(lines[0]), Path(lines[1]), lines[2]):
            return None
        options = ("--no-optional-locks", "--literal-pathspecs", f"--git-dir={probe}", f"--work-tree={work_tree}")
        # "dirty" still shows a moved or staged submodule; its own files are read as a work tree of their own.
        report = ("status", "--porcelain", "--untracked-files=normal", "--ignore-submodules=dirty", "--", str(folder))
        status = await _git(*options, *report)
    return None if status is None else sum(1 for line in status.splitlines() if line.strip())


async def require_deletable(root: Path, folder: Path, path: str, entries: int, *, recursive: bool, force: bool) -> None:
    """Refuse (409) to delete *folder*, which holds *entries* and was asked for as *path*, without the flag it needs."""
    if entries and not recursive:
        message = f"Directory '{path}' is not empty ({entries} entries); pass recursive=true to delete it"
        raise _refusal(FOLDER_NOT_EMPTY, message, entries)
    if force or not entries:
        return
    if ".git" in folder.relative_to(root).parts:  # git reports nothing about its own folder
        raise _unknown(path)
    for work_tree, part in await run_in_file_executor(_work_trees, root, folder):
        changes = await _uncommitted_changes(work_tree, part)
        if changes is None:
            raise _unknown(path)
        if changes:
            message = f"'{path}' holds {changes} uncommitted change(s); pass force=true to delete anyway"
            raise _refusal(UNCOMMITTED_WORK, message, changes)


def _refusal(code: str, message: str, count: int | None) -> HTTPException:
    return HTTPException(status_code=409, detail={"code": code, "message": message, "count": count})


def _unknown(path: str) -> HTTPException:
    message = f"Cannot verify whether '{path}' holds uncommitted work; pass force=true to delete anyway"
    return _refusal(UNCOMMITTED_WORK_UNKNOWN, message, None)
