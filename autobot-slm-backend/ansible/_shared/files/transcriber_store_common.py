# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the backup and the restore of the transcriber's store share (#24151); run as root, standard library only.

Folders are opened part by part without following a link, and files are reached from such a descriptor, so a link
put into a tree the service user can write does not lead root outside it. SQLite opens a database by its path, so
a live database is read by the service user, never by root (see ``copy_database``).
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path

#: The folder a backup holds the store in, and the list of what is in it.
BACKUP_SUBDIR = "transcriber"
MANIFEST_NAME = "store.json"
SIDE_FILES = ("-wal", "-shm", "-journal")
CHUNK = 1024 * 1024
_SNAPSHOT = Path(__file__).with_name("transcriber_store_snapshot.py")
GIB = 1024**3
# Fixed literal statements, never built from a name: nothing is interpolated into SQL.
_COUNT_SQL = {
    "projects": "SELECT COUNT(*) FROM projects",
    "recordings": "SELECT COUNT(*) FROM recordings",
    "speakers": "SELECT COUNT(*) FROM speakers",
    "segments": "SELECT COUNT(*) FROM segments",
    "notes": "SELECT COUNT(*) FROM notes",
    "transcript_versions": "SELECT COUNT(*) FROM transcript_versions",
}


class StoreError(Exception):
    """The backup, verification or restore did not happen; the message says why."""


def open_folder(path: Path) -> int:
    """A descriptor of the folder at the absolute *path*, refused when any part of the path is a link."""
    flags = os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptor = os.open(path.anchor, flags)
    for part in path.parts[1:]:
        try:
            child = os.open(part, flags, dir_fd=descriptor)
        finally:
            os.close(descriptor)
        descriptor = child
    return descriptor


@contextlib.contextmanager
def parent_of(path: Path) -> Iterator[int]:
    """The descriptor of the folder *path* is in."""
    descriptor = open_folder(path.parent)
    try:
        yield descriptor
    finally:
        os.close(descriptor)


def open_file(path: Path, flags: int) -> int:
    """Open *path* itself, never what a link there points to; a new file is readable by its owner only."""
    with parent_of(path) as folder:
        return os.open(path.name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=folder)


def mode_of(path: Path) -> int:
    """The mode of what is at *path*, not of what a link there points to."""
    with parent_of(path) as folder:
        return os.stat(path.name, dir_fd=folder, follow_symlinks=False).st_mode


def make_folder(path: Path, mode: int = 0o700) -> None:
    with parent_of(path) as folder:
        with contextlib.suppress(FileExistsError):
            os.mkdir(path.name, mode, dir_fd=folder)


def set_rights(path: Path, owner: tuple[int, int], mode: int) -> None:
    """Give the folder at *path* to *owner*; a link there is refused."""
    with parent_of(path) as folder:
        descriptor = os.open(path.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=folder)
    try:
        os.fchown(descriptor, *owner)
        os.fchmod(descriptor, mode)
    finally:
        os.close(descriptor)


def rename(source: Path, target: Path) -> None:
    """Rename without replacing anything: a *target* that is there refuses."""
    with parent_of(source) as old, parent_of(target) as new:
        with contextlib.suppress(FileNotFoundError):
            os.stat(target.name, dir_fd=new, follow_symlinks=False)
            raise StoreError(f"{target} is already there; {source} is not renamed over it")
        os.rename(source.name, target.name, src_dir_fd=old, dst_dir_fd=new)
    for folder in {source.parent, target.parent}:
        fsync_path(folder)


def fsync_path(path: Path) -> None:
    """Have the file or folder at *path* on disk; a link there is refused."""
    descriptor = open_file(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def fsync_tree(root: Path) -> None:
    """Have everything under *root*, *root* itself and its entry in its folder on disk."""
    if root.is_dir():
        for folder, _, leaves in os.walk(root, topdown=False):
            for name in leaves:
                fsync_path(Path(folder) / name)
            fsync_path(Path(folder))
    else:
        fsync_path(root)
    fsync_path(root.parent)


def has_files(path: Path) -> bool:
    return path.is_dir() and any(not entry.is_dir() for entry in path.rglob("*"))


def require_space(folder: Path, needed: int, min_free_gb: float, buffer_percent: float) -> None:
    """Fail unless *needed* bytes plus the buffer fit and ``min_free_gb`` stays free, as pre-migration-check does."""
    free = shutil.disk_usage(folder).free
    required = int(needed * (1 + buffer_percent / 100))
    if free - required < min_free_gb * GIB:
        raise StoreError(
            f"not enough space at {folder}: {required / GIB:.2f} GB needed and {min_free_gb:g} GB must stay "
            f"free, {free / GIB:.2f} GB free. Nothing of the transcriber's data was written"
        )


def sha256_of_handle(handle) -> str:
    digest = hashlib.sha256()
    while block := handle.read(CHUNK):
        digest.update(block)
    return digest.hexdigest()


def sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return sha256_of_handle(handle)


def copy_file(source: Path, target: Path, owner: tuple[int, int] | None = None, mode: int = 0o600) -> dict:
    """Copy one file and read the copy back; it is root's alone until *owner* gets it with *mode*."""
    digest, size = hashlib.sha256(), 0
    with os.fdopen(open_file(source, os.O_RDONLY), "rb") as reader:
        seen = os.fstat(reader.fileno()).st_mode
        if not stat.S_ISREG(seen):
            raise StoreError(f"{source} is not a plain file")
        with os.fdopen(open_file(target, os.O_RDWR | os.O_CREAT | os.O_EXCL), "w+b") as writer:
            while block := reader.read(CHUNK):
                digest.update(block)
                size += len(block)
                writer.write(block)
            writer.seek(0)
            if sha256_of_handle(writer) != digest.hexdigest():
                raise StoreError(f"the copy of {source} does not match what was read")
            if owner:
                os.fchown(writer.fileno(), *owner)
                os.fchmod(writer.fileno(), mode)
    return {"sha256": digest.hexdigest(), "size": size, "mode": stat.S_IMODE(seen)}


def check_database(path: Path) -> dict[str, int]:
    """Rows per known table of a database copy that passes SQLite's integrity check."""
    try:
        with contextlib.closing(sqlite3.connect(path)) as db:  # sqlite-defaults: a copy of ours, only read
            verdict = db.execute("PRAGMA integrity_check").fetchone()[0]
            if verdict != "ok":
                raise StoreError(f"{path.name} failed its integrity check: {verdict}")
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            return {name: db.execute(sql).fetchone()[0] for name, sql in _COUNT_SQL.items() if name in tables}
    except sqlite3.Error as exc:
        raise StoreError(f"{path.name} cannot be read as a database: {exc}") from exc


def _snapshot(source: Path, target: Path, user: tuple[int, int]) -> None:
    """Copy the database in use with the rights of *user*, so root never opens it by its path."""
    rights = {"user": user[0], "group": user[1], "extra_groups": []} if os.geteuid() == 0 else {}
    run = subprocess.run(  # nosec B603  # this interpreter and our own script, no shell
        [sys.executable, "-I", "-", str(source), str(target)],
        input=_SNAPSHOT.read_text(encoding="utf-8"),
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        cwd=target.parent,
        check=False,
        **rights,
    )
    if run.returncode:
        raise StoreError(f"the database {source} could not be copied: {run.stdout.strip() or run.stderr.strip()}")


def _require_own_file(path: Path, owner: int) -> None:
    """Refuse a handed-over *path* that is not a plain file of *owner* with this one name."""
    with os.fdopen(open_file(path, os.O_RDONLY), "rb") as handle:
        info = os.fstat(handle.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_uid != owner or info.st_nlink != 1:
        raise StoreError(f"what was handed over in {path.parent} is not the copy that was asked for")


def copy_database(source: Path, target: Path, user: tuple[int, int], handover_root: Path) -> dict:
    """A consistent copy of a database in use, as one self-contained file that is checked.

    *user* writes it into a folder only it can write, under *handover_root*; root then takes it over.
    """
    mode = mode_of(source)
    if not stat.S_ISREG(mode):
        raise StoreError(f"the database {source} is not a plain file")
    handover = Path(tempfile.mkdtemp(prefix=".transcriber-handover-", dir=handover_root))
    try:
        os.chown(handover, *user)
        copied = handover / "copy.db"
        _snapshot(source, copied, user)
        _require_own_file(copied, user[0])
        entry = copy_file(copied, target)
    finally:
        shutil.rmtree(handover)  # our own hand-over folder
    return {**entry, "mode": stat.S_IMODE(mode), "rows": check_database(target)}


def safe_name(name: str) -> str:
    """A name from a manifest that stays inside its folder."""
    if os.path.isabs(name) or ".." in Path(name).parts:
        raise StoreError(f"the backup's list holds the unsafe name {name!r}")
    return name


def report(command: str, action: Callable[[], str]) -> int:
    """Run one command of a tool: print what came of it and return its exit code."""
    try:
        message = action()
    except (StoreError, OSError, sqlite3.Error) as exc:
        sys.stdout.write(f"TRANSCRIBER {command.upper()} FAILED: {exc}\n")
        return 1
    sys.stdout.write(f"{message}\n")
    return 0
