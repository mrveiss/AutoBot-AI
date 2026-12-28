# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Load a repaired config.yaml before a read, without reading a file that is still broken again (#23738)."""

import os
from pathlib import Path
from typing import Any

from config.loader import REPAIRED_SINCE_LOAD, ConfigFileUnloadableError
from config.sync_ops import reload_if_repaired


def _stamp(path: Path) -> tuple:
    """What changes when the file at *path* does, without reading it."""
    try:
        stat = os.stat(path)
    except OSError:
        return (str(path), None)
    return (str(path), stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)


class RepairCheck:
    """:func:`reload_if_repaired` for readers: a failed check is not repeated while both files are unchanged."""

    def __init__(self) -> None:
        self._failed: tuple | None = None

    def load(self, manager: Any) -> bool:
        """Load config.yaml if memory missed it and it can be loaded now. Returns True when it reloaded.

        A file that cannot be loaded is not an error here: a read serves memory, and every writer refuses.
        """
        base = getattr(manager, "base_config_file", None)
        if str(base) not in getattr(manager, "_missed_files", ()):
            return False
        files = (base, getattr(manager, "settings_file", None))
        stamp = tuple(_stamp(path) for path in files if path is not None)
        if stamp == self._failed:
            return False
        try:
            reloaded = reload_if_repaired(manager)
        except ConfigFileUnloadableError as e:
            if not str(e).endswith(REPAIRED_SINCE_LOAD):  # that one is pending a reload, not a broken file
                self._failed = stamp
            return False
        self._failed = None
        return reloaded
