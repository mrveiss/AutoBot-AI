# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every entry of every file-size ceiling table is at least its file's current length, and its file exists.

The size hooks only look at staged files and the ratchet tests judge growth against the merge base, so two
branches that each stay under a ceiling can still merge into a tree where a file sits above it. This reads the
checked-out tree, so in CI it measures the merged tree. There is no exemption list: an entry whose file is gone
fails too, and the fix is to drop the entry.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from repo_tests._paths import repo_root

from tools.lint._file_size_guard import count_lines

REPO_ROOT = repo_root()
_TABLE_SOURCES = {
    "python": "scripts/python_file_size_known_large.py",
    "frontend": "scripts/frontend_file_size_known_large.py",
    "shell": "scripts/check_shell_file_size.py",
}


def _load_table(rel: str) -> dict[str, int]:
    """``KNOWN_LARGE`` of the module at *rel*, loaded by path (scripts/ is not a package)."""
    spec = importlib.util.spec_from_file_location("_ceiling_table_" + Path(rel).stem, REPO_ROOT / rel)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return dict(module.KNOWN_LARGE)


def _offenders(table: dict[str, int]) -> list[str]:
    found = []
    for rel, ceiling in sorted(table.items()):
        lines = count_lines(REPO_ROOT / rel)
        if lines is None:
            found.append(f"{rel}: listed with ceiling {ceiling} but missing or unreadable; drop the entry")
        elif lines > ceiling:
            found.append(f"{rel}: {lines} lines is above its ceiling {ceiling}")
    return found


@pytest.mark.parametrize("gate", sorted(_TABLE_SOURCES))
def test_no_ceiling_is_below_the_length_of_its_file(gate):
    table = _load_table(_TABLE_SOURCES[gate])
    assert table, f"the {gate} ceiling table loaded empty; the check would pass vacuously"
    assert _offenders(table) == []
