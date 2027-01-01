# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a transcriber store relocation run still owes its approval, kept on disk (#23526). All BLOCKING.

A run's comment and audit entry are written after it ran. A failed run leaves nothing else behind, so what is owed
is put in a file before the writing and removed once both are stored; the next start completes what is left. Each
run has a file and an identity of its own, and whoever writes holds the file's lock. The files are under the data
directory, not in the store that a relocation replaces.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterator

from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config

logger = get_logger(__name__)

_DIRECTORY = "transcriber-owed-records"

#: What :func:`claimed_owed_record` found: the record is the caller's to write, another holds it, or it is done.
CLAIMED, HELD, GONE = "claimed", "held", "gone"

#: Runs whose record could not be put on disk; this process is the only one that knows them.
_unkept: set[str] = set()


@dataclass(frozen=True)
class OwedRecord:
    run_id: str
    approval_id: str | None
    ok: bool
    body: str
    #: The parts the run itself is known to have stored (``comment``, ``audit``).
    have: tuple[str, ...] = ()
    #: Written again from what a restart left: what is stored is looked up before anything is written.
    rebuilt: bool = False


def new_run_id() -> str:
    return uuid.uuid4().hex


def comment_id(record: OwedRecord) -> uuid.UUID:
    """The id the run's comment is stored under, so that it is found again and cannot be stored twice."""
    return uuid.uuid5(uuid.NAMESPACE_URL, f"autobot:transcriber-run:{record.run_id}")


def _owed_dir() -> Path:
    return Path(config.path.data_path) / _DIRECTORY


def _path_of(record: OwedRecord) -> Path:
    return _owed_dir() / f"{record.run_id}.json"


def save_owed_record(record: OwedRecord) -> None:
    """Put the record on disk, whole or not at all. One already there is left as it is."""
    path = _path_of(record)
    try:
        if path.exists():
            return
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        unfinished = path.with_suffix(f".{os.getpid()}.tmp")
        descriptor = os.open(unfinished, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as out:
            json.dump(asdict(record), out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(unfinished, path)
    except OSError as exc:
        _unkept.add(record.run_id)
        logger.error("A relocation record could not be kept for a restart: %s", type(exc).__name__)


def first_attempt(record: OwedRecord) -> bool:
    """True once per run, for the holder of the claim; afterwards what is stored has to be looked up."""
    try:
        os.close(os.open(_path_of(record).with_suffix(".tried"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except OSError:
        return False
    return True


def forget_owed_record(record: OwedRecord) -> None:
    _unkept.discard(record.run_id)
    try:
        _path_of(record).unlink(missing_ok=True)
        _path_of(record).with_suffix(".tried").unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("A stored relocation record could not be cleared: %s", type(exc).__name__)


def owed_records() -> list[OwedRecord]:
    records = []
    for path in sorted(_owed_dir().glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            records.append(OwedRecord(**{**data, "have": tuple(data.get("have", ()))}))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            logger.error("A kept relocation record cannot be read: %s", type(exc).__name__)
    return records


@contextlib.contextmanager
def claimed_owed_record(record: OwedRecord) -> Iterator[str]:
    """``CLAIMED`` while this caller alone may write *record*, else ``HELD`` or ``GONE``; never waits."""
    if record.run_id in _unkept:
        yield CLAIMED
        return
    path = _path_of(record)
    try:
        descriptor = os.open(path, os.O_RDONLY)
    except FileNotFoundError:
        yield GONE
        return
    except OSError:
        yield HELD
        return
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield HELD
            return
        try:
            current = os.path.samestat(os.fstat(descriptor), os.stat(path))
        except OSError:
            current = False  # removed between the open and the lock: its writer finished it
        yield CLAIMED if current else GONE
    finally:
        os.close(descriptor)
