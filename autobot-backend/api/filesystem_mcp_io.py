# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""File reads and writes behind the filesystem bridge's routes (#22474).

The routes validate paths; the callables here are handed validated paths, or the validator itself.
"""

from __future__ import annotations

import contextlib
import io
import logging
import os
import stat
import tempfile
from pathlib import Path
from typing import Callable, List, Tuple
from uuid import UUID

import aiofiles
from fastapi import HTTPException, Request

from autobot_shared.generated_file_output import write_atomically
from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
from autobot_shared.ssot_config import config
from constants.path_constants import PATH
from services.mcp_admin_access import run_token_principal
from utils.io_executor import run_in_file_executor
from utils.workspaces_root import (
    CHAT_WORKSPACE,
    bind_workspace_claim,
    overlaps_install_root,
    resolved_workspaces_root,
    session_workspace_path,
    workspace_owner,
)

logger = get_logger(__name__)

#: The bridge's temporary folder: writable, as is a chat's own workspace. A worker gets the same ``TMPDIR``.
TEMP_WRITE_DIR = os.path.join(tempfile.gettempdir(), "autobot", "")


def workspaces_write_root() -> Path | None:
    """The workspaces folder writes may go to; None when it is unset, relative, ``/`` or overlaps the install."""
    configured = config.path.workspaces_dir
    if not configured or not os.path.isabs(configured):
        return None
    root = resolved_workspaces_root(config.path)
    return None if overlaps_install_root(root) else root  # "/" contains the install root


def _temp_write_root() -> Path | None:
    """The temporary folder writes may go to, made if missing; None unless it is this service's own.

    It must be a real folder below ``/``, owned by the service user and closed to writes by group and others: its
    parent is shared with other users of the host, who could otherwise put their own files or links in it.
    """
    name = TEMP_WRITE_DIR.rstrip(os.sep)
    if not os.path.isabs(name):
        return None
    try:
        with contextlib.suppress(FileExistsError):
            os.mkdir(name, 0o700)
        found = os.lstat(name)
    except OSError as exc:
        log_once(logger, logging.WARNING, "temp-missing", "Temporary folder not writable: %s", type(exc).__name__)
        return None
    if not stat.S_ISDIR(found.st_mode) or found.st_uid != os.geteuid() or found.st_mode & 0o022:
        reason = "it must be a folder of the service user that group and others cannot write to"
        log_once(logger, logging.WARNING, "temp-refused", "Temporary folder not writable: %s", reason)
        return None
    return Path(os.path.realpath(name))


def reaches_another_workspace(resolved: Path, own: Path | None, write: bool) -> bool:
    """Whether *resolved* reaches into the workspaces folder other than the chat's *own* folder.

    A write may neither go there nor take in the whole folder, so a temporary folder inside the workspaces folder is
    not writable. A read may take in the whole folder, as a listing does, but reaches no other chat's files.
    """
    if not config.path.workspaces_dir:
        return False
    root = resolved_workspaces_root(config.path)
    if Path(str(PATH.PROJECT_ROOT)).resolve().is_relative_to(root):  # "/" or a parent of the install: unusable
        return False
    if write and root.is_relative_to(resolved):
        return True
    return resolved.is_relative_to(root) and not (own and resolved.is_relative_to(own))


def chat_workspace_folder() -> Path | None:
    """The running call's own chat workspace, strictly inside the workspaces folder; None without a sound claim.

    Derived from the claim's company and the token's own chat, so no token can name another chat's folder. A link
    anywhere below the workspaces folder is refused.
    """
    claim, root = CHAT_WORKSPACE.get(), workspaces_write_root()
    if claim is None or root is None:
        return None
    try:
        company = UUID(claim[0])
    except ValueError:
        return None
    folder = Path(session_workspace_path(root, company, workspace_owner(claim[1])))
    return folder if Path(os.path.realpath(folder)) == folder else None


def write_roots(folder: Path | None) -> List[str]:
    """Every folder writes may go to, given the chat's *folder*. An empty list refuses every write."""
    return [str(root) for root in (folder, _temp_write_root()) if root is not None]


async def bind_chat_workspace(request: Request) -> None:
    """Router dependency: the workspace claim of the request's run token, validated; nothing else can set it."""
    bind_workspace_claim(await run_token_principal(request))


def _new_file_mode(status_path: str = "/proc/self/status") -> int:
    """The mode this process's umask gives a new file.

    Read from the kernel: ``os.umask`` can only be read by setting it, which races with every other thread.
    Owner-only when it cannot be read, so that a new file is never more open than the service meant.
    """
    try:
        with open(status_path, encoding="utf-8", errors="replace") as status:
            umask = next(int(line.split()[1], 8) for line in status if line.startswith("Umask:"))
    except (OSError, StopIteration, ValueError, IndexError):
        return 0o600
    return 0o666 & ~umask


def _replace_file(path: str, content: str) -> None:
    """Replace the file at the validated *path* in one step, so a stopped write never leaves half a file.

    An existing file keeps its mode, owner and group (not ACLs or extended attributes); a new one follows the
    service's umask. A target that is not a regular file, or that this process may not write,
    is refused: a rename in a writable folder would otherwise get past the file's own permissions.
    """
    target = Path(path)
    if target.exists() and not (target.is_file() and os.access(target, os.W_OK)):
        raise PermissionError("target is not a writable regular file")
    write_atomically(target, content, keep_owner=True, new_mode=_new_file_mode())


async def replace_file(path: str, content: str) -> None:
    """:func:`_replace_file` off the event loop."""
    await run_in_file_executor(_replace_file, path, content)


def _decoded(path: str, raw: bytes) -> dict:
    """What the batch answers for the bytes read from *path*, and how many they were."""
    try:
        content = io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8").read()  # newlines as a text read gives them
    except UnicodeDecodeError:
        return {"error": {"path": path, "error": "Not a UTF-8 text file"}, "read": len(raw)}
    return {"result": {"path": path, "content": content, "size_bytes": len(raw)}, "read": len(raw)}


async def _read_one(path: str, validate: Callable[[str], str], max_bytes: int, left: int) -> dict:
    """One file of a batch: ``{"result": ...}`` or ``{"error": ...}``, with ``read`` when bytes were read.

    *left* is what the batch may still read.
    """
    try:
        safe_path = validate(path)
    except HTTPException:
        return {"error": {"path": path, "error": "Access denied"}}

    try:
        if not await run_in_file_executor(os.path.exists, safe_path):
            return {"error": {"path": path, "error": "File not found"}}
        if not await run_in_file_executor(os.path.isfile, safe_path):
            return {"error": {"path": path, "error": "Not a file"}}
        file_size = await run_in_file_executor(os.path.getsize, safe_path)
        if file_size > max_bytes:
            return {"error": {"path": path, "error": f"File too large ({file_size} bytes)"}}
        over = {"error": {"path": path, "error": f"Not read: a batch is limited to {max_bytes} bytes in total"}}
        if file_size > left:
            return over
        async with aiofiles.open(safe_path, "rb") as f:
            raw = await f.read(left + 1)  # no more than is left, and one byte to see that the file has grown
        return {**over, "read": len(raw)} if len(raw) > left else _decoded(path, raw)
    except OSError:
        return {"error": {"path": path, "error": "Failed to read file"}}
    except Exception:
        return {"error": {"path": path, "error": "Internal server error"}}


async def read_batch(paths: List[str], validate: Callable[[str], str], max_bytes: int) -> Tuple[list, list]:
    """Read *paths* in order into ``(results, errors)``, never more than *max_bytes* of file content in all."""
    results: list = []
    errors: list = []
    left = max_bytes
    for path in paths:
        item = await _read_one(path, validate, max_bytes, left)
        left = max(0, left - item.get("read", 0))  # a file that was read counts, whatever came of it
        if "result" in item:
            results.append(item["result"])
        else:
            errors.append(item["error"])
    return results, errors
