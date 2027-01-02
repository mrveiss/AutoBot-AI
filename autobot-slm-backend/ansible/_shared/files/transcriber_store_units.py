# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a restore can put back on its own (#24151).

A store that holds nothing is restored whole. One that holds something is taken apart: its database, each of its
folders and each other file, so that a lost or corrupt one is put back while an intact one stays. In a folder that
holds files, and in a separate upload folder that does, each backed-up file that is not there is put back on its
own, and no file that is there is touched. A destination that is, or holds, a mount point is refused before
anything is stopped: it cannot be renamed.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import transcriber_store_common as common
from transcriber_store_common import StoreError

_MOUNTS = Path("/proc/self/mountinfo")


def suffixes(kind: str) -> tuple[str, ...]:
    """What moves with a destination: a database takes its side files, moved first so none is left to replay."""
    return (*common.SIDE_FILES, "") if kind == "database" else ("",)


def unused(kind: str, destination: str, places: dict) -> bool | None:
    """Whether this host's backend uses *destination* and it holds nothing; None when it does not use it.

    A corrupt database holds nothing that can be used; it is set aside under a dated name, never removed.
    """
    stores = {s["path"]: s for s in places["stores"]}
    if kind == "store":
        return stores[destination]["unused"] if destination in stores else None
    if kind == "uploads":
        return None if destination != places["uploads"] else not common.has_files(Path(destination))
    configured = kind == "database" and destination == places["database"]
    parent = str(Path(destination).parent)
    roots = [*stores, places["uploads"]] if kind == "file" and places["uploads"] else list(stores)
    if not configured and not any(Path(destination).is_relative_to(path) for path in roots):
        return None
    if destination in places.get("corrupt", []):
        return True
    if configured:
        return not places["database_has_rows"]
    if kind == "database":
        return None if parent not in stores else not stores[parent]["holds_data"]
    if kind == "folder":
        return not common.has_files(Path(destination))
    return not os.path.lexists(destination)


def _folder_unit(part: dict, top: str) -> dict:
    inside = {name[len(top) + 1 :]: entry for name, entry in part["files"].items() if name.startswith(f"{top}/")}
    folders = part["folders"].items()
    modes = {os.path.relpath(name, top): mode for name, mode in folders if Path(name).parts[:1] == (top,)}
    return {
        "kind": "folder",
        "source": f"{part['source']}/{top}",
        "from": f"{part['name']}/{top}",
        "files": inside,
        "folders": modes,
    }


def _lost_files(part: dict, names: list[str]) -> list[dict]:
    """Each of *names* that is not there. A database is left out: it cannot go back without its side files."""
    found = []
    for name in names:
        source, entry = f"{part['source']}/{name}", part["files"][name]
        if "rows" not in entry and not os.path.lexists(source):
            one = {"kind": "file", "source": source, "from": part["name"], "files": {name: entry}, "folders": {}}
            found.append(one)
    return found


def _split(part: dict, db_name: str) -> list[dict]:
    """The database, each folder with files and each other file of a store."""
    loose = [name for name in part["files"] if "/" not in name]
    found = [
        {
            "kind": "database" if name == db_name else "file",
            "source": f"{part['source']}/{name}",
            "from": part["name"],
            "files": {name: part["files"][name]},
            "folders": {},
        }
        for name in loose
    ]
    tops = sorted({name.split("/", 1)[0] for name in part["files"] if "/" in name})
    for top in tops:
        found.append(_folder_unit(part, top))
        if common.has_files(Path(found[-1]["source"])):
            found += _lost_files(part, [name for name in part["files"] if name.startswith(f"{top}/")])
    return found


def units_of(part: dict, places: dict) -> list[dict]:
    """The units of one backed-up *part*, as this host is now."""
    source = part["source"]
    empty = unused(part["kind"], source, places)
    if part["kind"] == "database" or empty is None or empty or not os.path.isdir(source):
        return [{**part, "from": part["name"]}]
    if part["kind"] == "uploads":
        return [{**part, "from": part["name"]}, *_lost_files(part, list(part["files"]))]
    return _split(part, places["db_name"])


def mount_points() -> list[str]:
    """Every mount point of this host, as the kernel lists them (it writes a space as ``\\040``)."""
    fields = (line.split()[4] for line in _MOUNTS.read_text(encoding="utf-8").splitlines())
    return [re.sub(r"\\([0-7]{3})", lambda code: chr(int(code[1], 8)), field) for field in fields]


def refuse_mount_points(destination: str) -> None:
    for mount in mount_points():
        if Path(mount).is_relative_to(destination):
            raise StoreError(
                f"{mount} is a mount point, which a restore cannot rename; nothing was stopped or written. "
                f"Unmount it, run the restore again, then move what was restored onto that volume and mount it"
            )
