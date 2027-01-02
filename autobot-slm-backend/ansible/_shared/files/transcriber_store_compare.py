# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Whether a new backup of the transcriber's store lost something the one before held (#24151).

A backup with such a loss is kept, marked ``transcriber.SUSPECT`` and reported as a failure; it is never what a
later run is compared with, and it does not count as complete, so it pushes no older backup out.
"""

from __future__ import annotations

import json
from pathlib import Path

import node_backup_folders as folders
from transcriber_store_common import BACKUP_SUBDIR, MANIFEST_NAME, StoreError

#: Written beside the backup's content when the run saw that this node has no transcriber store.
NONE_MARKER = "transcriber.NONE"
SUSPECT_MARKER = "transcriber.SUSPECT"
_FAILED_MARKERS = ("transcriber.FAILED", SUSPECT_MARKER)


def read_manifest(backup_path: Path) -> dict:
    listing = backup_path / BACKUP_SUBDIR / MANIFEST_NAME
    try:
        return json.loads(listing.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise StoreError(f"the list of the backed-up transcriber files cannot be read: {exc}") from exc


def _older(dest: Path) -> list[Path]:
    """The earlier backups of this node whose transcriber part neither failed nor is suspect, newest first."""
    node, _, epoch = dest.name.rpartition("-")
    if not epoch.isdigit():
        return []
    return [
        folder
        for made, folder in folders.siblings(dest.parent, node)
        if made < int(epoch) and not any((folder / marker).exists() for marker in _FAILED_MARKERS)
    ]


def older_with_data(dest: Path) -> Path | None:
    """The newest earlier backup that holds the store, unless a newer one records that the node has none."""
    for folder in _older(dest):
        # the second name: what a backup made before #24151 has
        if any((folder / name).is_file() for name in (f"{BACKUP_SUBDIR}/{MANIFEST_NAME}", "transcriber.db")):
            return folder
        if (folder / NONE_MARKER).is_file():
            return None
    return None


def databases(manifest: dict) -> dict[str, dict]:
    """The rows per table of every database a manifest lists, by where it was."""
    found = {}
    for part in manifest["parts"]:
        for name, entry in part["files"].items():
            if "rows" in entry:
                where = part["source"] if part["kind"] == "database" else str(Path(part["source"]) / name)
                found[where] = entry["rows"]
    return found


def _with_files(manifest: dict) -> set[str]:
    """The places that had a file other than a database."""
    return {p["source"] for p in manifest["parts"] if any("rows" not in entry for entry in p["files"].values())}


def _copied(manifest: dict) -> set[str]:
    return {str(Path(part["source"]) / name) for part in manifest["parts"] for name in part["files"]}


def _other_files(manifest: dict) -> set[str]:
    """Every copied file that is not a database, by where it was."""
    return {
        str(Path(part["source"]) / name)
        for part in manifest["parts"]
        for name, entry in part["files"].items()
        if "rows" not in entry
    }


def _lost_rows(before: dict[str, dict], now: dict[str, dict], name: str) -> list[str]:
    reasons = []
    for path, rows in before.items():
        if not sum(rows.values()):
            continue
        if path not in now:
            reasons.append(f"the database {path}, which {name} holds, is gone")
        elif not sum(now[path].values()):
            reasons.append(f"{path} has no row left; {name} holds rows")
        elif rows.get("recordings") and not now[path].get("recordings"):
            reasons.append(f"{path} lists no recording any more; {name} holds some")
    return reasons


def suspicions(dest: Path, manifest: dict) -> list[str]:
    """Why this backup may stand for a loss: what was expected and is not there."""
    reasons = list(manifest["not_there"])
    now = databases(manifest)
    older = next((f for f in _older(dest) if (f / BACKUP_SUBDIR / MANIFEST_NAME).is_file()), None)
    older = older if older == older_with_data(dest) else None  # a newer one records that there is no store
    before = read_manifest(older) if older else None
    # Said once: an accepted backup without a database is what the next one is compared with.
    if _with_files(manifest) and not now and (before is None or databases(before)):
        reasons.append("there are files but no database")
    if before is None:
        return reasons
    reasons += _lost_rows(databases(before), now, older.name)
    reasons += [f"{p} held files in {older.name} and holds none" for p in _with_files(before) - _with_files(manifest)]
    # A replaced disk: the new store may already hold a new recording, but none of the earlier files.
    if (held := _other_files(before)) and not held & _other_files(manifest):
        reasons.append(f"none of the {len(held)} file(s) that {older.name} holds is in this backup")
    # By file name: a move of the store rewrites the paths the database holds.
    held_before = {Path(path).name for path in _copied(before)}
    if lost := {Path(path).name for path in manifest["missing_recordings"]} & held_before:
        reasons.append(f"{len(lost)} recording(s) that {older.name} holds are not on disk any more")
    return reasons
