# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""File reads and writes behind the filesystem bridge's routes (#22474).

The routes validate paths; the callables here are handed validated paths, or the validator itself.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, List, Tuple

import aiofiles
from fastapi import HTTPException

from autobot_shared.generated_file_output import write_atomically
from utils.io_executor import run_in_file_executor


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


async def _read_one(path: str, validate: Callable[[str], str], max_bytes: int, left: int) -> dict:
    """One file of a batch: ``{"result": ...}`` or ``{"error": ...}``; *left* is what the batch may still read."""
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
        if file_size > left:
            return {"error": {"path": path, "error": f"Not read: a batch is limited to {max_bytes} bytes in total"}}
        async with aiofiles.open(safe_path, "r", encoding="utf-8") as f:
            content = await f.read()
        return {"result": {"path": path, "content": content, "size_bytes": file_size}}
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
        if "result" in item:
            left -= item["result"]["size_bytes"]
            results.append(item["result"])
        else:
            errors.append(item["error"])
    return results, errors
