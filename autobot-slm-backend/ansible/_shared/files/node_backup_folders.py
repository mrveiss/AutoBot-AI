# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A node's backup folders ``<node>-<epoch>``: which may be pruned, and whether a new one fits (#24151).

``backup-node-data.yml`` sends this file to ``python3 -`` before it writes anything. Standard library only.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import time
from pathlib import Path

#: Written by the playbook when every part of that run succeeded, and otherwise the parts that did not.
COMPLETE_MARKER = "BACKUP.COMPLETE"
INCOMPLETE_MARKER = "BACKUP.INCOMPLETE"
GIB = 1024**3
_DAY = 86400
SPACE_SETTING = "backup_space_estimate_percent"


def siblings(backup_dir: Path, node: str) -> list[tuple[int, Path]]:
    """``(epoch, folder)`` of every backup of exactly *node*, newest first."""
    pattern = re.compile(rf"{re.escape(node)}-(\d+)")
    found = []
    for entry in backup_dir.iterdir() if backup_dir.is_dir() else []:
        match = pattern.fullmatch(entry.name)
        if match and entry.is_dir() and not entry.is_symlink():
            found.append((int(match[1]), entry))
    return sorted(found, reverse=True)


def prune_node_backups(backup_dir: Path, node: str, days: int, keep: int) -> str:
    """Remove a folder past *days* only when at least *keep* newer complete backups exist."""
    if keep < 1:
        raise ValueError("at least one complete backup has to be kept")
    removed, held, newer_complete = [], 0, 0
    found = siblings(backup_dir, node) if days > 0 else []
    stuck = _why_not_complete(found[0][1]) if found else ""
    for _, folder in found:
        try:
            age = time.time() - folder.stat().st_mtime
        except FileNotFoundError:
            continue  # removed since it was listed
        if age >= days * _DAY and newer_complete >= keep:
            shutil.rmtree(folder)
            removed.append(folder.name)
            continue
        held += age >= days * _DAY
        newer_complete += (folder / COMPLETE_MARKER).is_file()
    message = f"PRUNED {len(removed)} expired backup(s) of {node}: {', '.join(removed)}"
    if held and stuck:
        message += (
            f"\nNOT PRUNED: {held} backup(s) past retention stay, as fewer than {keep} newer ones are complete; "
            f"the disk fills until runs are complete again. {stuck}"
        )
    return message


def _why_not_complete(last: Path) -> str:
    """What kept the last run from being complete; empty when it was."""
    if (last / COMPLETE_MARKER).is_file():
        return ""
    try:
        return f"{last.name} failed in: {(last / INCOMPLETE_MARKER).read_text(encoding='utf-8').strip()}"
    except FileNotFoundError:
        return f"{last.name} did not finish, or was made before backups were marked"


def _size(path: Path) -> int:
    """Bytes of the files at or under *path*; links are not followed, what vanishes meanwhile counts nothing."""
    names = [path] if path.is_file() else (Path(top) / name for top, _, leaves in os.walk(path) for name in leaves)
    total = 0
    for name in names:
        try:
            total += name.lstat().st_size
        except FileNotFoundError:
            continue
    return total


def check_space(
    backup_dir: Path, sources: list[Path], min_free_gb: float, buffer_percent: float, estimate_percent: float = 100
) -> str:
    """Fail unless ``estimate_percent`` of *sources*, uncompressed, plus the buffer fit beside ``min_free_gb``.

    0 skips the check.
    """
    if estimate_percent <= 0:
        return f"SPACE: not checked ({SPACE_SETTING}={estimate_percent:g})"
    existing = next(folder for folder in (backup_dir, *backup_dir.parents) if folder.is_dir())
    free = shutil.disk_usage(existing).free
    required = int(sum(map(_size, sources)) * estimate_percent / 100 * (1 + buffer_percent / 100))
    figures = f"{required / GIB:.2f} GB needed, {min_free_gb:g} GB must stay free, {free / GIB:.2f} GB free"
    if free - required < min_free_gb * GIB:
        raise ValueError(
            f"not enough space at {backup_dir}: {figures}. Nothing was copied. To recover: free space on that "
            f"disk, or move backup folders without {COMPLETE_MARKER} (then the oldest others) elsewhere, or "
            "name a larger disk with backup_dir. The sizes are counted uncompressed: if the backup will be "
            f"smaller, set {SPACE_SETTING} to the share to count (0 skips this check)"
        )
    return f"SPACE: {figures}"


def _arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["prune", "space"])
    parser.add_argument("sources", nargs="*", type=Path, help="space: everything the backup reads")
    parser.add_argument("--backup-dir", type=Path, required=True)
    parser.add_argument("--node")
    parser.add_argument("--days", type=int)
    parser.add_argument("--keep", type=int)
    parser.add_argument("--min-free-gb", type=float)
    parser.add_argument("--buffer-percent", type=float)
    parser.add_argument("--estimate-percent", type=float, default=100)
    return parser.parse_intermixed_args(argv)


def main(argv: list[str]) -> int:
    args = _arguments(argv)
    try:
        if args.command == "prune":
            message = prune_node_backups(args.backup_dir, args.node, args.days, args.keep)
        else:
            margins = (args.min_free_gb, args.buffer_percent, args.estimate_percent)
            message = check_space(args.backup_dir, args.sources, *margins)
    except (ValueError, OSError) as exc:
        sys.stdout.write(f"BACKUP {args.command.upper()} FAILED: {exc}\n")
        return 1
    sys.stdout.write(f"{message}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
