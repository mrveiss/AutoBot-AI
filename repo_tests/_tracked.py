# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The tracked files under a directory, for a guard's discoverer (#19912).

A discoverer that walks the filesystem also counts untracked build output, so its
population moves with what happens to lie on one machine.
"""

from __future__ import annotations

from pathlib import Path

from tools.lint._scan_helpers import tracked_paths_if_any


def tracked_paths_under(base: Path, *patterns: str) -> list[Path]:
    """The tracked files that ``base.rglob(pattern)`` names, sorted; every file without a pattern.

    A pattern names the file, at any depth. Empty when *base* is not a directory or holds no such
    file. *base* must lie in a git checkout: a git failure raises.
    """
    if not base.is_dir():
        return []
    specs = [spec for p in patterns for spec in ((p,) if p.startswith("*") else (p, f"*/{p}"))]
    found = (base / rel for rel in tracked_paths_if_any(base, *specs))
    return sorted(path for path in found if path.is_file())
