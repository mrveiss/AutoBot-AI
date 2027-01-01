# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The saved destinations, in the data directory, and the one process that forwards them (#24415).

The file holds credentials (their storage is #22635's to decide), so it is written readable by the service
user only. The backend runs several worker processes: they share this file, and a lock beside it makes sure
only one of them forwards, so no line is sent once per worker.
"""

from __future__ import annotations

import fcntl
import json
from pathlib import Path
from typing import IO, Any, Dict, Optional, Tuple

from autobot_shared.runtime_data_paths import runtime_data_dir
from autobot_shared.secret_file import write_private_file
from autobot_shared.ssot_config import config

CONFIG_FILE_NAME = "log_forwarding.json"


def default_config_path() -> Path:
    """``<data directory>/log_forwarding.json``: writable by the service user, outside the code."""
    return runtime_data_dir(config.path.data_path) / CONFIG_FILE_NAME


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
    """The saved settings, empty when nothing was saved; raises when the file cannot be read."""
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("the saved log forwarding settings are not an object")
    return data


def write_saved(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_private_file(path, json.dumps(data, indent=2))


def take_forwarding_lock(path: Path) -> Optional[IO]:
    """The open lock file when this process may forward; None when another one does. Closing it gives it up."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path.with_suffix(".lock"), "a", encoding="utf-8")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle
