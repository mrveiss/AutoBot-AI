# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which files and repositories are the project's own, among all that the file and git tools may read (#23752).

The filesystem bridge reads the project root, its temporary folder and the calling chat's workspace; the git bridge
reads repositories below the project root. What a tool, a chat or another source put there is not the project's own.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from autobot_shared.log_dir import temp_base
from autobot_shared.security.path_validator import enters_code_sources, opens_as_named, validate_path
from utils.workspaces_root import resolved_workspaces_root

#: The filesystem bridge's temporary folder. By name only: an import touches nothing on disk.
BRIDGE_TEMP_DIR = os.path.join(temp_base(), "autobot", "")


def _in_another_repository(resolved: Path, root: Path, own_checkout: Path) -> bool:
    """Whether a folder between *root* and *resolved* is a repository, other than the project's *own_checkout*."""
    depth = len(resolved.relative_to(root).parts)
    return any(
        folder != own_checkout and (folder / ".git").exists() for folder in [resolved, *resolved.parents][:depth]
    )


def in_project_tree(path: object, paths: Any) -> bool:
    """Whether the file or repository at *path* is the project's own, under the SSOT path settings *paths*.

    Judged where *path* really leads. Not the project's own: the bridge's temporary folder, the workspaces folder,
    the managed checkouts of code sources, and a repository nested in the project. A path that is relative, cannot
    be read or is spelled otherwise than it is opened is not either.
    """
    if not isinstance(path, str) or not os.path.isabs(path):
        return False
    try:
        resolved = validate_path(path, allowed_roots=[paths.base_dir])
        root = Path(os.path.realpath(paths.base_dir))
        others = [Path(os.path.realpath(BRIDGE_TEMP_DIR)), resolved_workspaces_root(paths)]
        if any(other is not None and resolved.is_relative_to(other) for other in others):
            return False
        if not opens_as_named(path) or enters_code_sources(resolved, root):
            return False
        return not _in_another_repository(resolved, root, Path(os.path.realpath(paths.code_source_dir)))
    except (OSError, ValueError):
        return False
