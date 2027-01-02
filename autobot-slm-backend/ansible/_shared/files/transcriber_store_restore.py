# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Put the transcriber's store back from a node backup, only where nothing is stored (#24151, #17038).

An unused destination is renamed to ``<name>.before-restore``, never removed, a database together with its WAL and
journal. What still holds data is kept as it is and only what was lost is put back (``transcriber_store_units``); a
restore with nothing lost is refused. A record that only root can write says what a run is doing: the services it has
to start again, the backup, and each staged copy. A run that was stopped part way is finished by running it again with
the same backup. Copies are only removed while nothing has been renamed into place.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import fcntl
import itertools
import json
import os
import pwd
import shutil
import sqlite3
import stat
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

import transcriber_store_archive as archive
import transcriber_store_common as common
import transcriber_store_named as named
import transcriber_store_units as units
from transcriber_store_common import BACKUP_SUBDIR, StoreError

#: Siblings of a restore destination. Not the relocation's ``.unused-store``: that would refuse a later move.
RESTORING_SUFFIX = ".restoring"
ASIDE_SUFFIX = ".before-restore"
_STAGING, _SWAPPING = "staging", "swapping"


def _destination(unit: dict, places: dict) -> Path | None:
    """Where *unit* goes: where it came from. None when what is there holds data and stays."""
    source = unit["source"]
    unused = units.unused(unit["kind"], source, places)
    if unused is None:
        raise StoreError(f"the backup holds {source}, which this host's backend does not use; nothing is restored")
    if os.path.islink(source):
        raise StoreError(f"{source} is a link; nothing is restored")
    if os.path.exists(source) and not unused:
        return None
    units.refuse_mount_points(source)
    suffixes = units.suffixes(unit["kind"])
    # A corrupt database is set aside under its own dated name, so an earlier restore's leftover is no obstacle.
    if source not in places.get("corrupt", []) and any(os.path.lexists(source + s) for s in suffixes):
        if taken := [s for s in suffixes if os.path.lexists(source + ASIDE_SUFFIX + s)]:
            raise StoreError(f"{source}{ASIDE_SUFFIX}{taken[0]} is already there; resolve it first")
    return Path(source)


def _refuse_restore(
    manifest: dict, places: dict, backup_path: Path, reader: tuple
) -> tuple[list[tuple[dict, Path]], list[str], str]:
    """``(unit, destination)`` for each lost unit, the places kept and what stays away; or why nothing is restored."""
    targets, kept = [], []
    for unit in [unit for part in manifest["parts"] for unit in units.units_of(part, places)]:
        if destination := _destination(unit, places):
            targets.append((unit, destination))
        else:
            kept.append(unit["source"])
    targets, told = named.only_wanted(targets, manifest, places, backup_path, reader)
    if not targets:
        held = f"{', '.join(kept)} already holds data; a restore never overwrites it (#17038)"
        raise StoreError(f"{held}. {told}" if told else held)
    return targets, kept, told


def _reader(owner: tuple[int, int] | None, handover: Path | None) -> tuple[tuple[int, int], Path]:
    """The account that copies a database in use, and where it hands the copy over."""
    return owner or (os.geteuid(), os.getegid()), handover or Path(tempfile.gettempdir())


def _existing_parent(path: Path) -> Path:
    return next(parent for parent in path.parents if parent.is_dir())


def check_restore(places: dict, backup_path: Path, min_free_gb: float, buffer_percent: float, reader: tuple) -> tuple:
    """Everything that can refuse a fresh restore, before anything is written or stopped."""
    # The missing recordings are reported, so a backup that lacks some is still verified.
    archive.verify_store_backup(backup_path, min_free_gb, buffer_percent, allow_missing=True)
    targets, kept, told = _refuse_restore(archive.read_manifest(backup_path), places, backup_path, reader)
    needed: dict[int, tuple[Path, int]] = {}
    for unit, destination in targets:
        parent = _existing_parent(destination)
        _, total = needed.get(parent.stat().st_dev, (parent, 0))
        total += sum(entry["size"] for entry in unit["files"].values())
        needed[parent.stat().st_dev] = (parent, total)
    for folder, total in needed.values():
        common.require_space(folder, total, min_free_gb, buffer_percent)
    return targets, kept, told


def _read_record(record: Path) -> dict:
    try:
        return json.loads(record.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError as exc:
        raise StoreError(f"the restore record {record} cannot be read: {exc}") from exc


def _write_record(record: Path, entry: dict) -> None:
    """Replace the record in one step, on disk before the work it describes starts."""
    new = record.with_name(record.name + ".new")
    with os.fdopen(common.open_file(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC), "w", encoding="utf-8") as writer:
        json.dump(entry, writer)
        writer.flush()
        os.fsync(writer.fileno())
    os.replace(new, record)
    folder = os.open(record.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


@contextlib.contextmanager
def _run_lock(record: Path) -> Iterator[None]:
    """One restore at a time, in a record folder nobody but root can write."""
    record.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = record.parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise StoreError(f"{record.parent} is not a folder that only this user can write; nothing is done")
    descriptor = common.open_file(record.with_name(record.name + ".lock"), os.O_RDWR | os.O_CREAT)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise StoreError("another restore of the transcriber is running") from None
        yield
    finally:
        os.close(descriptor)


def _staged_left(entry: dict) -> list[dict]:
    return [part for part in entry.get("parts", []) if os.path.lexists(part["staging"])]


def _pending(entry: dict) -> bool:
    """A run was stopped after it began to rename copies into place."""
    return entry.get("phase") == _SWAPPING and bool(_staged_left(entry))


def _done(entry: dict, backup_path: Path, places: dict) -> bool:
    """A run put everything of this backup in place and was stopped before its record was closed."""
    parts = entry.get("parts", [])
    if entry.get("phase") != _SWAPPING or entry.get("backup") != str(backup_path) or _staged_left(entry):
        return False
    return bool(parts) and all(
        os.path.lexists(p["destination"]) and units.unused(p["kind"], p["destination"], places) is False for p in parts
    )


def _manual(record: Path, entry: dict) -> str:
    services = " ".join(entry.get("services", []))
    if entry.get("phase") != _SWAPPING:
        copies = ", ".join(part["staging"] for part in _staged_left(entry))
        return f"Nothing was renamed. The next run removes the incomplete copies: {copies}"
    lines = [f"Run the restore again with backup_path={entry['backup']}, or by hand with {services} stopped:"]
    for part in _staged_left(entry):
        lines.append(
            f"  move what is at {part['destination']} (with any -wal, -shm, -journal) to {part['aside']}, "
            f"then rename {part['staging']} to {part['destination']}"
        )
    lines.append(f"  then remove {record} and run: systemctl start {services}")
    return "\n".join(lines)


def _refuse_other_backup(entry: dict, backup_path: Path) -> None:
    if entry["backup"] != str(backup_path):
        raise StoreError(f"an interrupted restore of {entry['backup']} has to be finished first; nothing is done")


def _superseded(entry: dict, run: str) -> bool:
    """True when the record is not this run's: a later run noted its services, or has closed the record since."""
    return bool(run) and entry.get("run") != run


def _refuse_superseded(entry: dict, run: str) -> None:
    if _superseded(entry, run):
        raise StoreError("another restore run has taken over; this one does nothing more")


def _hold_stores(places: dict) -> list[int]:
    """Take each store's lock, so no process has it open while it is replaced; a missing lock is not made."""
    held = []
    for store in places["stores"]:
        lock = Path(store["path"] + ".lock")
        if lock.is_file():
            held.append(common.open_file(lock, os.O_RDWR))
            try:
                fcntl.flock(held[-1], fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise StoreError(f"{store['path']} is open in a running process; stop the backend first") from None
    return held


def _make_parents(path: Path, owner: tuple[int, int]) -> None:
    for parent in [parent for parent in reversed(path.parents) if not parent.exists()]:
        common.make_folder(parent, 0o750)
        common.set_rights(parent, owner, 0o750)


def _stage(folder: Path, unit: dict, staging: Path, owner: tuple[int, int]) -> None:
    """Build *unit* at *staging*, with the access rights it had and the service user as owner, on disk."""
    if unit["kind"] in ("database", "file"):
        ((name, entry),) = unit["files"].items()
        common.copy_file(folder / common.safe_name(name), staging, owner, entry["mode"])
    else:
        common.make_folder(staging)
        inside = {Path(common.safe_name(name)) for name in unit["folders"]}
        for name in unit["files"]:
            inside |= set(Path(common.safe_name(name)).parents)
        by_depth = sorted(inside - {Path(".")}, key=lambda path: len(path.parts))
        for name in by_depth:
            common.make_folder(staging / name)
        for name, entry in unit["files"].items():
            common.copy_file(folder / name, staging / name, owner, entry["mode"])
        # Deepest first and the top last: until then nobody but root can reach into the copy.
        for name in [*reversed(by_depth), Path(".")]:
            common.set_rights(staging / name, owner, unit["folders"].get(str(name), 0o750))
    common.fsync_tree(staging)


def _planned(unit: dict, destination: Path, places: dict) -> dict:
    """What the record keeps of *unit*: where it goes, and the hashes its copy has to have."""
    aside = f"{destination}{ASIDE_SUFFIX}"
    if str(destination) in places.get("corrupt", []):
        aside = f"{destination}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}"
    return {
        "kind": unit["kind"],
        "staging": f"{destination}{RESTORING_SUFFIX}",
        "destination": str(destination),
        "aside": aside,
        "files": {name: entry["sha256"] for name, entry in unit["files"].items()},
    }


def _check_staged(part: dict) -> None:
    """The copy an interrupted run left is still what the backup holds."""
    staging = Path(part["staging"])
    for name, checksum in part["files"].items():
        path = staging if part["kind"] in ("database", "file") else staging / common.safe_name(name)
        with os.fdopen(common.open_file(path, os.O_RDONLY), "rb") as handle:
            if common.sha256_of_handle(handle) != checksum:
                raise StoreError(f"the staged copy {staging} has changed since it was made; nothing is moved")


def _discard(planned: list[dict]) -> None:
    """Remove copies that were built and not put in place."""
    for part in planned:
        staging = Path(part["staging"])
        if not staging.name.endswith(RESTORING_SUFFIX):
            raise StoreError(f"{staging} is not a copy a restore makes; it is left as it is")
        if staging.is_dir() and not staging.is_symlink():
            shutil.rmtree(staging, ignore_errors=True)
        else:
            staging.unlink(missing_ok=True)


def _aside_moves(part: dict) -> list[tuple[Path, Path]]:
    """What is at the destination now, and the free name it is set aside under."""
    destination = part["destination"]
    there = [s for s in units.suffixes(part["kind"]) if os.path.lexists(destination + s)]
    names = itertools.chain([part["aside"]], (f"{part['aside']}-{number}" for number in itertools.count(2)))
    free = next(name for name in names if not any(os.path.lexists(name + s) for s in there))
    return [(Path(destination + s), Path(free + s)) for s in there]


def _swap(planned: list[dict]) -> None:
    """Rename each staged copy into place, what is there aside first; undo all of it on a failure."""
    done: list[tuple[Path, Path]] = []
    try:
        for part in planned:
            for source, target in [*_aside_moves(part), (Path(part["staging"]), Path(part["destination"]))]:
                common.rename(source, target)
                done.append((source, target))
    except BaseException:
        for source, target in reversed(done):
            common.rename(target, source)
        raise


def _finish(entry: dict, places: dict) -> str:
    """Put the copies an interrupted run still has into place; nothing that holds data is moved."""
    left = _staged_left(entry)
    for part in left:
        unused = units.unused(part["kind"], part["destination"], places)
        if unused is None or (os.path.lexists(part["destination"]) and not unused):
            raise StoreError(f"{part['destination']} holds data or is no longer used; nothing is moved")
        _check_staged(part)
    for part in left:
        _swap([part])
    return f"RESTORED (finished an interrupted run): {', '.join(p['destination'] for p in entry['parts'])}"


def _refuse_leftover(planned: list[dict]) -> None:
    """A copy no record of ours explains is not removed: a person looks at it."""
    for part in planned:
        if os.path.lexists(part["staging"]):
            raise StoreError(f"{part['staging']} is already there, left by an earlier restore; resolve it first")


def _restored_message(backup_path: Path, planned: list[dict], kept: list[str], told: str) -> str:
    message = f"RESTORED: {', '.join(part['destination'] for part in planned)}"
    if kept:
        message += f". Kept as it is: {', '.join(kept)}"
    if gone := archive.read_manifest(backup_path)["missing_recordings"]:
        message += f". WARNING: the backup lacked {len(gone)} recording(s)"
    return f"{message}. {told}" if told else message


def _restore_fresh(
    places: dict, backup_path: Path, record: Path, owner: tuple, space: tuple, handover: Path | None
) -> str:
    """Stage every part, note that the swap begins, then swap."""
    targets, kept, told = check_restore(places, backup_path, *space, _reader(owner, handover))
    planned = [_planned(unit, destination, places) for unit, destination in targets]
    _refuse_leftover(planned)
    noted = {key: value for key, value in _read_record(record).items() if key in ("services", "run")}
    entry = {"services": [], **noted, "backup": str(backup_path), "phase": _STAGING, "parts": planned}
    _write_record(record, entry)
    try:
        for (unit, destination), one in zip(targets, planned):
            _make_parents(destination, owner)
            _stage(backup_path / BACKUP_SUBDIR / common.safe_name(unit["from"]), unit, Path(one["staging"]), owner)
        _write_record(record, {**entry, "phase": _SWAPPING})
    except BaseException:
        _discard(planned)
        raise
    try:
        _swap(planned)
    except BaseException:
        if len(_staged_left(entry)) == len(planned):  # the undo went through: all of them are copies again
            _discard(planned)
        raise
    return _restored_message(backup_path, planned, kept, told)


def restore(
    places: dict,
    backup_path: Path,
    record: Path,
    owner: tuple[int, int],
    min_free_gb: float,
    buffer_percent: float,
    run: str = "",
    handover: Path | None = None,
) -> str:
    """Restore, or finish the run that was stopped part way."""
    with _run_lock(record):
        _refuse_superseded(_read_record(record), run)  # under the lock, before *places* is relied on
        held = _hold_stores(places)
        try:
            entry = _read_record(record)
            if _pending(entry):
                _refuse_other_backup(entry, backup_path)
                return _finish(entry, places)
            if _done(entry, backup_path, places):
                return f"RESTORED (already in place): {', '.join(p['destination'] for p in entry['parts'])}"
            if entry.get("phase") == _STAGING:
                _discard(entry["parts"])  # copies of a run that renamed nothing
            return _restore_fresh(places, backup_path, record, owner, (min_free_gb, buffer_percent), handover)
        finally:
            for descriptor in held:
                os.close(descriptor)


def may_restore(
    places: dict,
    backup_path: Path,
    record: Path,
    min_free_gb: float,
    buffer_percent: float,
    run: str = "",
    owner: tuple[int, int] | None = None,
    handover: Path | None = None,
) -> str:
    """What ``restore`` would do, asked before the services are stopped."""
    with _run_lock(record):
        entry = _read_record(record)
        _refuse_superseded(entry, run)
        if entry.get("phase") == _STAGING:
            _discard(entry["parts"])  # copies of a run that renamed nothing, which would count against the space
    if _pending(entry):
        _refuse_other_backup(entry, backup_path)
        return f"MAY RESTORE: finishes the interrupted restore of {backup_path}"
    if _done(entry, backup_path, places):
        return f"MAY RESTORE: {backup_path} is already in place"
    targets, _, told = check_restore(places, backup_path, min_free_gb, buffer_percent, _reader(owner, handover))
    listed = f"MAY RESTORE: {', '.join(str(destination) for _, destination in targets)}"
    return f"{listed}. {told}" if told else listed


def planned_services(show: str) -> tuple[list[str], list[str]]:
    """``(stop, start)`` from ``systemctl show``.

    Stopped: every installed unit that runs, is about to, or is enabled. Started: those that run, are about to, or
    are enabled and failed. One that is enabled and inactive was stopped by somebody, and stays so.
    """
    stop, start = [], []
    for block in show.strip().split("\n\n"):
        unit = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        if unit.get("LoadState") != "loaded":
            continue
        name = unit["Id"].removesuffix(".service")
        running = unit.get("ActiveState") in ("active", "reloading", "activating")
        enabled = unit.get("UnitFileState") in ("enabled", "enabled-runtime")
        if running or enabled:
            stop.append(name)
        if running or (enabled and unit.get("ActiveState") == "failed"):
            start.append(name)
    return stop, start


def note_services(record: Path, show: str, run: str = "") -> str:
    """Record what is to be started again, with what an earlier run stopped; prints what to stop and start."""
    with _run_lock(record):
        entry = _read_record(record)
        earlier = entry.get("services", [])
        stop, start = planned_services(show)
        names = sorted(set(earlier) | set(start))
        _write_record(record, {**entry, "services": names, "run": run})
        return json.dumps({"stop": sorted(set(stop) | set(earlier)), "start": names, "earlier": bool(earlier)})


def status(record: Path, run: str = "") -> str:
    """Whether the services may be started: not while the store is half swapped. The record is left as it is."""
    with _run_lock(record):
        entry = _read_record(record)
        if _superseded(entry, run):
            return "SUPERSEDED: a later restore run has the record and starts the services"
        if _pending(entry):
            return f"HALF-SWAPPED: the services stay stopped until this is finished. {_manual(record, entry)}"
        return "WHOLE"


def close(record: Path, run: str = "") -> str:
    """Remove the record, unless a staged copy is still waiting."""
    with _run_lock(record):
        entry = _read_record(record)
        if _superseded(entry, run):
            return f"KEPT: {record} is a later restore run's"
        if _staged_left(entry):
            return f"KEPT: {record}. {_manual(record, entry)}"
        record.unlink(missing_ok=True)
        return "CLOSED"


def _arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["note-services", "check-restore", "restore", "status", "close"])
    parser.add_argument("--record", type=Path, required=True, help="what a run is doing, in a root-only folder")
    parser.add_argument("--run", default="", help="what names this run among those that share the record")
    parser.add_argument("--unit-states", help="what systemctl show printed of the services, base64")
    parser.add_argument("--places", help="what the locator printed, base64")
    parser.add_argument("--backup", type=Path, help="one node backup's folder")
    parser.add_argument("--owner", help="the account that owns restored files and reads the database in use")
    parser.add_argument("--handover-dir", type=Path, help="where that account hands its database copy over")
    parser.add_argument("--min-free-gb", type=float)
    parser.add_argument("--buffer-percent", type=float)
    args = parser.parse_args(argv)
    if args.command in ("check-restore", "restore") and None in (args.min_free_gb, args.buffer_percent):
        parser.error("--min-free-gb and --buffer-percent are required")
    if args.command in ("check-restore", "restore") and not args.owner:
        parser.error("--owner is required")
    return args


def _dispatch(args: argparse.Namespace) -> str:
    if args.command == "note-services":
        return note_services(args.record, base64.b64decode(args.unit_states).decode("utf-8"), args.run)
    if args.command in ("status", "close"):
        return (status if args.command == "status" else close)(args.record, args.run)
    places = json.loads(base64.b64decode(args.places))
    folder, space = args.backup.resolve(), (args.min_free_gb, args.buffer_percent)
    account = pwd.getpwnam(args.owner)
    owner = (account.pw_uid, account.pw_gid)
    handover = args.handover_dir.resolve() if args.handover_dir else None
    if args.command == "check-restore":
        return may_restore(places, folder, args.record, *space, run=args.run, owner=owner, handover=handover)
    return restore(places, folder, args.record, owner, *space, run=args.run, handover=handover)


def _run(args: argparse.Namespace) -> str:
    """A failure that leaves a copy waiting says how to finish by hand."""
    try:
        return _dispatch(args)
    except (StoreError, OSError, sqlite3.Error) as exc:
        entry = _read_record(args.record)
        if _pending(entry):
            raise StoreError(f"{exc}\n{_manual(args.record, entry)}") from exc
        raise


def main(argv: list[str]) -> int:
    args = _arguments(argv)
    return common.report(args.command, lambda: _run(args))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
