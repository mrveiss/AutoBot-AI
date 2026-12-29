# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one atomic file replacement and dry-run report for generator scripts (#18964).

``write_atomically`` and ``report_output`` were declared verbatim in
``enhance_workflow_ui.py`` and ``npu_worker_design.py``; ``write_atomically`` was
declared a third time in ``optimize_agents.py``.

The live config writers (``ConfigService``, the config manager's sync and async
writers) share the same helper, under :func:`exclusive_file_lock`, so a reader in
another process never sees a half-written config (#18482).
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import tempfile
import threading
from pathlib import Path
from typing import Iterator

_NEW_FILE_MODE = 0o644
#: The longest file name, in bytes, that the usual filesystems take.
NAME_MAX_BYTES = 255
#: What the temp name of :func:`write_atomically` adds: two dots, mkstemp's 8 characters and ".tmp".
_TEMP_NAME_EXTRA = 14
#: Lock paths this thread already holds: ``flock`` on a second open of the same file would block on the first.
_held_locks = threading.local()


def fit_filename(name: str, max_bytes: int = NAME_MAX_BYTES) -> str:
    """*name* cut to *max_bytes* on disk, never inside a character, keeping its suffix when that fits.

    Measured with ``os.fsencode``, so a name carrying surrogate escapes (undecodable bytes) does not raise.
    """
    if len(os.fsencode(name)) <= max_bytes:
        return name
    suffix = Path(name).suffix
    if len(os.fsencode(suffix)) >= max_bytes:
        suffix = ""
    room = max_bytes - len(os.fsencode(suffix))
    stem = name[: len(name) - len(suffix)][:room]  # a character is at least one byte
    while len(os.fsencode(stem)) > room:
        stem = stem[:-1]
    return stem + suffix


def write_atomically(
    file_path: Path, content: str, *, keep_owner: bool = False, new_mode: int = _NEW_FILE_MODE
) -> None:
    """Replace ``file_path``'s contents with ``content`` via temp-then-rename.

    A write that fails or is interrupted partway through would otherwise
    leave a truncated file on disk (#14546, #14563). Writing to a sibling temp
    file first and renaming it into place means ``file_path`` is only ever
    replaced once the new content is fully written -- the rename is atomic on
    the same filesystem, and a crash before it leaves any pre-existing file
    untouched. An existing file keeps its mode; a new one gets *new_mode*.
    *keep_owner* also keeps an existing file's owner and group. They are set before the rename, so a
    process that may not set them fails with the original still in place (#21570).
    """
    original = file_path.stat() if file_path.exists() else None
    original_mode = original.st_mode if original else new_mode
    temp_stem = fit_filename(file_path.name, NAME_MAX_BYTES - _TEMP_NAME_EXTRA)
    fd, tmp_name = tempfile.mkstemp(dir=file_path.parent, prefix=f".{temp_stem}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
            tmp_file.write(content)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())  # durable before the rename makes it the live file (#18482)
        if keep_owner and original:
            os.chown(tmp_name, original.st_uid, original.st_gid)
        os.chmod(tmp_name, original_mode)
        os.replace(tmp_name, file_path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


@contextlib.contextmanager
def exclusive_file_lock(file_path: Path) -> Iterator[None]:
    """Hold an exclusive ``flock`` on a sidecar ``<name>.lock`` beside ``file_path`` (#18482).

    The lock is on the sidecar, not on ``file_path``: :func:`write_atomically` replaces
    ``file_path`` by inode, so a lock on the target itself would be lost with the old inode.
    Reentrant on one thread, so a caller can hold it across a read-check-write whose inner
    write takes it again.
    """
    lock_path = file_path.with_name(f"{file_path.name}.lock")
    held = _held_locks.__dict__.setdefault("paths", set())
    if lock_path in held:
        yield
        return
    file_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        held.add(lock_path)
        try:
            yield
        finally:
            held.discard(lock_path)
            fcntl.flock(lock_file, fcntl.LOCK_UN)


def report_output(target: Path, content: str, apply_changes: bool) -> None:
    """Print what generating ``target`` would change (or just changed).

    Plain stdout is the contract of the generator CLIs that call this, so the
    ``print`` lines carry the documented exemption rather than going to a logger.
    """
    verb = "Wrote" if apply_changes else "Would write"
    if not target.exists():
        print(f"  {verb} {target} ({len(content)} bytes, new file)")  # noqa: print
        return

    existing = target.read_text(encoding="utf-8")
    if existing == content:
        print(f"  (unchanged) {target}: content already up to date")  # noqa: print
        return

    print(
        f"  {verb} {target} ({len(existing)} -> {len(content)} bytes, existing file would be replaced)"
    )  # noqa: print
