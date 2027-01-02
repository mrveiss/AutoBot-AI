# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A node's backup folders ``<node>-<epoch>``: which may be pruned, and whether a new one fits (#24151).

``backup-node-data.yml`` sends this file to ``python3 -`` before it writes anything. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

#: Written by the playbook when every part of that run succeeded, and otherwise the parts that did not.
COMPLETE_MARKER = "BACKUP.COMPLETE"
INCOMPLETE_MARKER = "BACKUP.INCOMPLETE"
#: The list of what a folder holds of the transcriber (``transcriber_store_archive``).
_TRANSCRIBER_LIST = "transcriber/store.json"
GIB = 1024**3
_DAY = 86400
SPACE_SETTING = "backup_space_estimate_percent"
_ROOM = (
    f"free space on that disk, or move backup folders without {COMPLETE_MARKER} (then the oldest others) "
    "elsewhere, or name a larger disk with backup_dir"
)


def siblings(backup_dir: Path, node: str) -> list[tuple[int, Path]]:
    """``(epoch, folder)`` of every backup of exactly *node*, newest first."""
    pattern = re.compile(rf"{re.escape(node)}-(\d+)")
    found = []
    for entry in backup_dir.iterdir() if backup_dir.is_dir() else []:
        match = pattern.fullmatch(entry.name)
        if match and entry.is_dir() and not entry.is_symlink():
            found.append((int(match[1]), entry))
    return sorted(found, reverse=True)


def is_complete(folder: Path) -> bool:
    """Marked complete, and not marked otherwise too."""
    return (folder / COMPLETE_MARKER).is_file() and not (folder / INCOMPLETE_MARKER).exists()


def _recordings(folder: Path) -> tuple[set[str], set[str]] | None:
    """``(files held, recordings lacking)`` of the transcriber in *folder*; None when its list cannot be read."""
    try:
        listing = json.loads((folder / _TRANSCRIBER_LIST).read_text(encoding="utf-8"))
        held = {os.path.realpath(Path(part["source"]) / name) for part in listing["parts"] for name in part["files"]}
        lacking = listing["missing_recordings"]
        if not all(map(os.path.isabs, lacking)):
            return None  # a relative name cannot be matched with a file that is held
        return held, set(map(os.path.realpath, lacking))
    except FileNotFoundError:
        return set(), set()
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _still_needed(folder: Path, newer: list[set[str] | None], keep: int) -> bool:
    """True while fewer than *keep* of the *newer* complete backups cover *folder*, or it is the last whole one.

    One covers it when no recording it lacks is among the files *folder* holds. *newer* is what each of them lacks.
    """
    listed = _recordings(folder)
    held, lacking = listed if listed else (None, None)
    covering = sum(1 for lacks in newer if lacks is not None and (not lacks or (held is not None and not lacks & held)))
    last_whole = bool(held) and not lacking and is_complete(folder) and set() not in newer
    return covering < keep or last_whole


def prune_node_backups(backup_dir: Path, node: str, days: int, keep: int) -> str:
    """Remove a folder past *days* only when *keep* newer complete backups cover what it holds."""
    if keep < 1:
        raise ValueError("at least one complete backup has to be kept")
    removed, held, needed, newer = [], 0, [], []
    found = siblings(backup_dir, node) if days > 0 else []
    stuck = _why_not_complete(found[0][1]) if found else ""
    for _, folder in found:
        try:
            age = time.time() - folder.stat().st_mtime
        except FileNotFoundError:
            continue  # removed since it was listed
        expired = age >= days * _DAY
        if expired and len(newer) >= keep:
            if not _still_needed(folder, newer, keep):
                shutil.rmtree(folder)
                removed.append(folder.name)
                continue
            needed.append(folder.name)
        elif expired:
            held += 1
        if is_complete(folder):
            listed = _recordings(folder)
            newer.append(listed[1] if listed else None)
    message = f"PRUNED {len(removed)} expired backup(s) of {node}: {', '.join(removed)}"
    return message + _not_pruned(held, stuck, needed, keep)


def _not_pruned(held: int, stuck: str, needed: list[str], keep: int) -> str:
    """What the run says about folders past retention that stay."""
    message = ""
    if held and stuck:
        message += (
            f"\nNOT PRUNED: {held} backup(s) past retention stay, as fewer than {keep} newer ones are complete; "
            f"the disk fills until runs are complete again. {stuck}"
        )
    if needed:
        message += (
            f"\nWARNING: kept past retention: {', '.join(needed)}. Newer backups lack recordings these hold, or "
            "none newer has every recording its database names. Restore the missing recordings, or remove these "
            "folders by hand once they are not wanted"
        )
    return message


def _why_not_complete(last: Path) -> str:
    """What kept the last run from being complete; empty when it was."""
    if is_complete(last):
        return ""
    try:
        return f"{last.name} failed in: {(last / INCOMPLETE_MARKER).read_text(encoding='utf-8').strip()}"
    except FileNotFoundError:
        return f"{last.name} did not finish, or was made before backups were marked"


def _file_size(path: str | Path) -> int:
    """Bytes of one file or link; 0 for one that vanished meanwhile."""
    try:
        return os.lstat(path).st_size
    except FileNotFoundError:
        return 0


def _files(root: Path):
    """Every file at or under *root*; links to folders are not followed."""
    if root.is_file():
        yield str(root)
    for top, _, leaves in os.walk(root):
        yield from (os.path.join(top, leaf) for leaf in leaves)


def _outermost(sources: list[Path]) -> list[Path]:
    """*sources* resolved, without one that equals or lies under another, so that nothing is counted twice."""
    kept: set[Path] = set()
    for path in sorted((source.resolve() for source in sources), key=lambda found: len(found.parts)):
        if not kept.intersection((path, *path.parents)):
            kept.add(path)
    return sorted(kept)


def _size(sources: list[Path]) -> int:
    return sum(_file_size(name) for root in _outermost(sources) for name in _files(root))


def _store_bytes(stores: list[Path]) -> int:
    """What the transcriber's tool writes uncompressed. Databases are left out: their copy's size is not known."""
    return sum(
        _file_size(name) for root in _outermost(stores) for name in _files(root) if ".db" not in os.path.basename(name)
    )


def _flat_copy_bytes(database_roots: list[Path], files: list[Path], not_copied: list[str]) -> int:
    """What the playbook copies as it is into the backup's folder: ``*.db`` under *database_roots*, and *files*."""
    found = {str(path) for path in files if path.is_file()}
    for name in (name for root in database_roots for name in _files(root)):
        leaf = os.path.basename(name)
        # As the playbook's `find` and its loop pick them; a transcriber.db is the transcriber tool's to copy.
        if leaf.endswith(".db") and not leaf.startswith(".") and leaf != "transcriber.db":
            if name not in not_copied and not os.path.islink(name):
                found.add(name)
    return sum(map(_file_size, found))


def _free(folder: Path) -> tuple[int, int]:
    """``(free to anyone, free to root)`` bytes; the playbook writes as root, which may use the reserved blocks."""
    disk = os.statvfs(folder)
    return shutil.disk_usage(folder).free, disk.f_bfree * disk.f_frsize


def check_space(
    backup_dir: Path,
    sources: list[Path],
    min_free_gb: float,
    buffer_percent: float,
    estimate_percent: float = 100,
    uncompressed: int = 0,
) -> str:
    """Fail only when the backup certainly does not fit: the *uncompressed* copies alone exceed the free space.

    Otherwise it warns when ``estimate_percent`` of *sources* plus the buffer leaves less than ``min_free_gb``.
    """
    if estimate_percent <= 0:
        return f"SPACE: not checked ({SPACE_SETTING}={estimate_percent:g})"
    available, for_root = _free(next(folder for folder in (backup_dir, *backup_dir.parents) if folder.is_dir()))
    if uncompressed > for_root:
        raise ValueError(
            f"not enough space at {backup_dir}: the parts copied without compression alone are "
            f"{uncompressed / GIB:.2f} GB, {for_root / GIB:.2f} GB is free. Nothing was copied. "
            f"To recover: {_ROOM}"
        )
    required = int(_size(sources) * estimate_percent / 100 * (1 + buffer_percent / 100))
    figures = f"{required / GIB:.2f} GB needed, {min_free_gb:g} GB must stay free, {available / GIB:.2f} GB free"
    if available - required >= min_free_gb * GIB:
        return f"SPACE: {figures}"
    return (
        f"WARNING: the backup may not fit at {backup_dir}: {figures}. The estimate counts everything "
        "uncompressed and most parts are compressed, so the run goes on; if the disk fills, the backup is not "
        f"marked {COMPLETE_MARKER}. To make room: {_ROOM}. {SPACE_SETTING} sets the share that is counted"
    )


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
    # space: what is written without compression, which is what a run can be refused for
    parser.add_argument("--store", action="append", default=[], type=Path, help="a transcriber store or upload folder")
    parser.add_argument("--sqlite-root", action="append", default=[], type=Path, help="its *.db files are copied")
    parser.add_argument("--plain-file", action="append", default=[], type=Path, help="a file copied as it is")
    parser.add_argument("--not-plain", action="append", default=[], help="a database another step copies")
    return parser.parse_intermixed_args(argv)


def _space(args: argparse.Namespace) -> str:
    uncompressed = _store_bytes(args.store) + _flat_copy_bytes(args.sqlite_root, args.plain_file, args.not_plain)
    margins = (args.min_free_gb, args.buffer_percent, args.estimate_percent)
    return check_space(args.backup_dir, args.sources, *margins, uncompressed)


def main(argv: list[str]) -> int:
    args = _arguments(argv)
    try:
        if args.command == "prune":
            message = prune_node_backups(args.backup_dir, args.node, args.days, args.keep)
        else:
            message = _space(args)
    except (ValueError, OSError) as exc:
        sys.stdout.write(f"BACKUP {args.command.upper()} FAILED: {exc}\n")
        return 1
    sys.stdout.write(f"{message}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
