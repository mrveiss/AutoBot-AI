# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Does the file behind a knowledge entry still exist? The one rule (#24433).

The doc indexer names a file relative to the documentation root (:func:`entry_name`), so a
bare ``os.path.exists`` asks about whatever directory the process runs in and reports every
indexed file as gone. Every job that removes or hides entries for a missing file asks here.
"""

from __future__ import annotations

import os
from pathlib import Path

#: Starts the ``file_path`` of a fetched web page (``web/<host>/<path>``): a name, not a file.
WEB_ENTRY_PREFIX = "web/"

FILE_PRESENT = "present"
FILE_MISSING = "missing"
#: The look established nothing: never a reason to remove an entry.
FILE_UNKNOWN = "unknown"
#: A web page, a URL, or a path outside the root: not judged by the file system.
NOT_A_FILE = "not_a_file"


def entry_name(file_path: str | Path, root: Path) -> str:
    """The ``file_path`` the doc indexer stores for *file_path* below *root*."""
    return os.path.relpath(file_path, root)


def is_file_entry(path: object) -> bool:
    """Whether *path* names a file at all, as opposed to a web page, a URL or an escape from the root."""
    if not isinstance(path, str) or not path.strip():
        return False
    return "://" not in path and not path.startswith(WEB_ENTRY_PREFIX) and ".." not in Path(path).parts


def root_problem(root: Path) -> str:
    """Why nothing below *root* can be judged; ``""`` when it can be listed and holds something."""
    try:
        with os.scandir(root) as listing:
            return "" if next(listing, None) is not None else "the documentation root is empty"
    except OSError as exc:
        return f"the documentation root cannot be read: {exc.strerror}"


def source_file_state(path: object, root: Path, *, outside_root: bool = False) -> str:
    """What is established about the file *path* names; a relative *path* is read below *root*.

    With *outside_root* an absolute path outside *root* is looked at too, and a file counts as missing only when
    the folder that held it still holds something else and no dead link stands in its place: an unmounted drive
    answers like a deleted file, also one that is mounted below *root* (#21383).
    """
    from knowledge import source_liveness as probe  # lazy: pulls the ORM

    if not is_file_entry(path):
        return NOT_A_FILE
    candidate = Path(root) / str(path)  # an absolute *path* replaces the root
    below_root = candidate.is_relative_to(root)
    if not (below_root or outside_root):
        return NOT_A_FILE
    if below_root and root_problem(root):
        return FILE_UNKNOWN
    try:
        outcome = probe.probe_path(str(candidate))
    except ValueError:  # an embedded NUL byte
        return FILE_UNKNOWN
    if outcome == probe.PROBE_RESOLVED:
        return FILE_PRESENT
    if outside_root:
        held = outcome == probe.PROBE_ABSENT and not candidate.is_symlink() and not root_problem(candidate.parent)
        return FILE_MISSING if held else FILE_UNKNOWN
    # Below a readable root a missing folder is a deleted folder.
    return FILE_MISSING if outcome in (probe.PROBE_ABSENT, probe.PROBE_PARENT_UNRESOLVABLE) else FILE_UNKNOWN
