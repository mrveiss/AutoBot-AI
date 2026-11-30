# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A SHA-256 over a plugin's manifest and importable code, recorded when an admin enables it (#21926).

The digest covers every ``plugin.json`` and every importable file (``.py``, sourceless ``.pyc``, and the
``.so`` / ``.pyd`` extension modules) under the plugin directory, by relative path and content, so an edit,
an added, removed or renamed file changes it. ``__pycache__`` is skipped (a cache, rebuilt on import).

Symlinks: one that resolves inside the directory contributes its link text AND the resolved content, and a
linked directory is descended once per path (a loop is recorded, never followed). One that resolves OUTSIDE the
directory cannot be vouched for, so the whole checksum becomes :data:`ESCAPING_LINK`, which
:func:`verify_content` always treats as a mismatch.
"""

import asyncio
import hashlib
import os
from enum import Enum
from pathlib import Path

CODE_SUFFIXES = frozenset({".py", ".pyc", ".so", ".pyd"})
MANIFEST_NAME = "plugin.json"
#: Recorded instead of a digest when a link leaves the plugin directory; never equal to a SHA-256 hex digest.
ESCAPING_LINK = "escaping-link"


class ContentCheck(str, Enum):
    """Result of comparing a plugin's files with the checksum recorded at enable."""

    MATCH = "match"
    MISMATCH = "mismatch"
    UNRECORDED = "unrecorded"


def _is_code(path: Path) -> bool:
    return path.suffix in CODE_SUFFIXES or path.name == MANIFEST_NAME


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _inside(root: Path, target: Path) -> bool:
    return target == root or root in target.parents


def _link_entries(link: Path, rel: str, root: Path, active: frozenset[Path], out: list[str]) -> bool:
    """Record one symlink; True when it resolves outside *root*."""
    text, target = os.readlink(link), link.resolve()
    if not _inside(root, target):
        out.append(f"{rel}\0escapes:{text}")
        return True
    if target.is_dir():
        out.append(f"{rel}\0dirlink:{text}")
        return _walk(target, rel + "/", root, active, out)
    body = _sha(target) if target.is_file() and _is_code(link) else "-"
    out.append(f"{rel}\0link:{text}\0{body}")
    return False


def _walk(directory: Path, rel: str, root: Path, active: frozenset[Path], out: list[str]) -> bool:
    """Append an entry per covered file under *directory*; True when any link left *root*."""
    real = directory.resolve()
    if real in active:
        out.append(f"{rel}\0loop")
        return False
    escaped = False
    for child in sorted(directory.iterdir(), key=lambda p: p.name):
        child_rel = rel + child.name
        if child.name == "__pycache__":
            continue
        if child.is_symlink():
            escaped = _link_entries(child, child_rel, root, active | {real}, out) or escaped
        elif child.is_dir():
            escaped = _walk(child, child_rel + "/", root, active | {real}, out) or escaped
        elif _is_code(child):
            out.append(f"{child_rel}\0{_sha(child)}")
    return escaped


def content_checksum(plugin_dir: Path) -> str:
    """SHA-256 hex digest of the manifest and code under *plugin_dir*, or :data:`ESCAPING_LINK` (blocking)."""
    root, out = plugin_dir.resolve(), []
    if _walk(root, "", root, frozenset(), out):
        return ESCAPING_LINK
    return hashlib.sha256("\n".join(out).encode("utf-8")).hexdigest()


async def checksum_async(plugin_dir: Path) -> str:
    """:func:`content_checksum` off the event loop."""
    return await asyncio.to_thread(content_checksum, plugin_dir)


async def verify_content(plugin_dir: Path, recorded: str | None) -> ContentCheck:
    """Compare the files with *recorded*. No recorded checksum is UNRECORDED, never a pass (fail closed)."""
    if not recorded:
        return ContentCheck.UNRECORDED
    current = await checksum_async(plugin_dir)
    if ESCAPING_LINK in (current, recorded):
        return ContentCheck.MISMATCH
    return ContentCheck.MATCH if current == recorded else ContentCheck.MISMATCH
