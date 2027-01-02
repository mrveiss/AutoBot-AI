# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which files and repositories are the project's own, among all that the file and git tools may read (#23752).

The project's own text is what the project ships. Below the project root there is also text that the running system,
a person, a chat or an installed package put there: runtime data, uploads, logs, backups, packages, other
repositories. That is not the project's own, and neither is anything that cannot be placed.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from autobot_shared.log_dir import temp_base
from autobot_shared.security.path_validator import enters_code_sources, opens_as_named, validate_path
from utils.file_categorization import BACKUP_DIRS, LOG_DIRS, LOG_EXTENSIONS, SKIP_DIRS
from utils.workspaces_root import resolved_workspaces_root

#: The filesystem bridge's temporary folder. By name only: an import touches nothing on disk.
BRIDGE_TEMP_DIR = os.path.join(temp_base(), "autobot", "")


#: Folders that hold no shipped text wherever they are: packages, builds, caches, other checkouts, backups, logs, and
#: ``data``, where every writer without a configured folder puts its files (``autobot_shared.runtime_data_paths``).
_NOT_SHIPPED = frozenset(name.lower() for name in SKIP_DIRS | BACKUP_DIRS | LOG_DIRS | {"data"})
#: The one hidden folder with text the project ships; the others belong to a tool or to a person.
_SHIPPED_HIDDEN = ".github"
#: Folders of the backend or the project root that the running system writes although the project ships them or
#: names them in code: settings and prompts edited on a page, promoted skills, added plugins, snapshots, experiments.
_WRITTEN_AT_RUN_TIME = (
    "config",
    "resources/prompts",
    "skills/builtin",
    "plugins/community-plugins",
    "snapshots",
    "autoresearch",
)
#: A folder that holds one of these is the root of another repository or of an installed Python environment.
_FOREIGN_ROOT_MARKS = (".git", "pyvenv.cfg")


def _written_folders(paths: Any, root: Path) -> list[Path]:
    """Every folder that the path settings *paths* or the code name for text that is written at run time."""
    configured = [
        BRIDGE_TEMP_DIR,
        paths.data_path,
        paths.logs_path,
        paths.models_path,
        paths.plugins_path / "community-plugins",
        paths.resolve(paths.legacy_transcripts_dir),
        *([paths.resolve(paths.upload_dir)] if paths.upload_dir else []),
        *([workspaces] if (workspaces := resolved_workspaces_root(paths)) else []),
    ]
    homes = (root, root / "autobot-backend")  # the backend is the install base itself, or a folder of the checkout
    return [Path(os.path.realpath(path)) for path in configured] + [
        home / name for home in homes for name in _WRITTEN_AT_RUN_TIME
    ]


def _in_unshipped_folder(folders: tuple[str, ...]) -> bool:
    """Whether one of *folders*, the names between the root and a file, is never the project's own."""
    return any(name.lower() in _NOT_SHIPPED or (name[:1] == "." and name != _SHIPPED_HIDDEN) for name in folders)


def _below_a_foreign_root(folder: Path, root: Path, own_checkout: Path) -> bool:
    """Whether *folder* or one between it and *root* starts a repository or an environment, *own_checkout* aside."""
    depth = len(folder.relative_to(root).parts)
    return any(
        place != own_checkout and any((place / mark).exists() for mark in _FOREIGN_ROOT_MARKS)
        for place in [folder, *folder.parents][:depth]
    )


def _is_shipped(resolved: Path, root: Path, paths: Any) -> bool:
    """Whether the real path *resolved*, below the real *root*, is where only the project's own text lies."""
    if any(resolved.is_relative_to(folder) for folder in _written_folders(paths, root)):
        return False
    folder = resolved if resolved.is_dir() else resolved.parent
    if resolved.suffix.lower() in LOG_EXTENSIONS or _in_unshipped_folder(folder.relative_to(root).parts):
        return False
    return not _below_a_foreign_root(folder, root, Path(os.path.realpath(paths.code_source_dir)))


def in_project_tree(path: object, paths: Any) -> bool:
    """Whether the file or repository at *path* is the project's own, under the SSOT path settings *paths*.

    Judged where *path* really leads, links followed. A path that is relative, cannot be read or is spelled
    otherwise than it is opened is not the project's own.
    """
    if not isinstance(path, str) or not os.path.isabs(path):
        return False
    try:
        resolved = validate_path(path, allowed_roots=[paths.base_dir])
        root = Path(os.path.realpath(paths.base_dir))
        if not opens_as_named(path) or enters_code_sources(resolved, root):
            return False
        return _is_shipped(resolved, root, paths)
    except (OSError, ValueError):
        return False
