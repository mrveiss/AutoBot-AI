# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A SHA-256 over a plugin's manifest and code files, recorded when an admin enables it (#21926).

The digest covers every ``plugin.json`` and ``*.py`` file under the plugin directory, by relative path and
content, so an edited, added, removed or renamed file changes it. A symlink is hashed by its target text and
never followed, so one cannot point at code outside the directory unnoticed.
"""

import asyncio
import hashlib
import os
from enum import Enum
from pathlib import Path

CODE_SUFFIXES = frozenset({".py"})
MANIFEST_NAME = "plugin.json"


class ContentCheck(str, Enum):
    """Result of comparing a plugin's files with the checksum recorded at enable."""

    MATCH = "match"
    MISMATCH = "mismatch"
    UNRECORDED = "unrecorded"


def _covered(path: Path) -> bool:
    return "__pycache__" not in path.parts and (path.suffix in CODE_SUFFIXES or path.name == MANIFEST_NAME)


def _file_digest(path: Path) -> str:
    if path.is_symlink():
        return hashlib.sha256(b"link:" + os.readlink(path).encode("utf-8")).hexdigest()
    return hashlib.sha256(path.read_bytes()).hexdigest()


def content_checksum(plugin_dir: Path) -> str:
    """SHA-256 hex digest of the manifest and code files under *plugin_dir* (blocking; see :func:`checksum_async`)."""
    outer = hashlib.sha256()
    for path in sorted(p for p in plugin_dir.rglob("*") if _covered(p.relative_to(plugin_dir)) and not p.is_dir()):
        outer.update(f"{path.relative_to(plugin_dir).as_posix()}\0{_file_digest(path)}\n".encode("utf-8"))
    return outer.hexdigest()


async def checksum_async(plugin_dir: Path) -> str:
    """:func:`content_checksum` off the event loop."""
    return await asyncio.to_thread(content_checksum, plugin_dir)


async def verify_content(plugin_dir: Path, recorded: str | None) -> ContentCheck:
    """Compare the files with *recorded*. No recorded checksum is UNRECORDED, never a pass (fail closed)."""
    if not recorded:
        return ContentCheck.UNRECORDED
    current = await checksum_async(plugin_dir)
    return ContentCheck.MATCH if current == recorded else ContentCheck.MISMATCH
