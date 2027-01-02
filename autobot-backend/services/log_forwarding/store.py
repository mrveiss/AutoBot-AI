# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The saved state, shared by the backend's worker processes (#24415).

One file in the data directory holds the destinations, whether forwarding is wanted, and for which start of the
service auto-start was decided. Every change is read, made and written under one lock, so no process undoes
another's. A second lock is held by the one process that forwards. The file holds credentials (their storage is
#22635's to decide), so it is written readable by the service user only.

Every function here blocks: call it in a thread.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import multiprocessing
import os
from pathlib import Path
from typing import IO, Any, Callable, Dict, Iterator, Optional, Tuple

import psutil

from autobot_shared.runtime_data_paths import runtime_data_dir
from autobot_shared.secret_file import write_private_file
from autobot_shared.ssot_config import config

CONFIG_FILE_NAME = "log_forwarding.json"


def default_config_path() -> Path:
    """``<data directory>/log_forwarding.json``: writable by the service user, outside the code."""
    return runtime_data_dir(config.path.data_path) / CONFIG_FILE_NAME


def service_start_id() -> str:
    """The same in every worker process of one start of the service, new after a restart of it.

    It names the process that started the workers (this one, when there is only one) and when it began.
    """
    parent = multiprocessing.parent_process()
    pid = parent.pid if parent else os.getpid()
    return f"{pid}:{psutil.Process(pid).create_time()}"


def saved_version(path: Path) -> Optional[Tuple[int, int, int]]:
    """What changes with every write of ``path``, or None when there is no file.

    The time alone can repeat within one clock tick, so the size and the inode count too.
    """
    try:
        now = path.stat()
    except FileNotFoundError:
        return None
    return now.st_mtime_ns, now.st_size, now.st_ino


def read_saved(path: Path) -> Dict[str, Any]:
    """The saved state, empty when nothing was saved; raises when the file cannot be read."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}  # only a file that is not there is empty; any other failure raises
    data = json.loads(text)
    if not isinstance(data, dict) or not isinstance(data.get("destinations", []), list):
        raise ValueError("the saved log forwarding settings are not in their form")
    return data


@contextlib.contextmanager
def settings_lock(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".settings.lock"), "a", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def update_saved(path: Path, change: Callable[[Dict[str, Any]], Any]) -> Any:
    """Read, ``change`` and write as one step. Nothing is written when ``change`` returns False or raises."""
    with settings_lock(path):
        data = read_saved(path)
        result = change(data)
        if result is not False:
            write_private_file(path, json.dumps(data, indent=2))
        return result


def _try_lock(path: Path) -> Optional[IO]:
    handle = open(path.with_suffix(".lock"), "a", encoding="utf-8")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


def take_forwarding_lock(path: Path) -> Optional[IO]:
    """The open lock file when this process may forward; None when another does. Closing it gives it up."""
    with settings_lock(path):  # so that a status question never holds it at the same moment
        return _try_lock(path)


def is_forwarding(path: Path) -> bool:
    """True when forwarding is wanted and some process holds the forwarding lock."""
    with settings_lock(path):
        if not read_saved(path).get("forwarding"):
            return False
        handle = _try_lock(path)
        if handle is None:
            return True
        handle.close()
        return False
