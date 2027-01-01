# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Back up the transcriber's store into a node backup, and verify such a backup (#24151, #20489).

Run as root from a folder only root can write (``_shared/tasks/transcriber_store_ship.yml``). A backup is built
under ``<name>.partial`` and renamed when all of it is there. All databases are copied first and the files are
listed after that, so a recording uploaded during the run is in the backup; one deleted during the run is a
warning. A run that found less than there should be says ``SUSPECT`` and marks the backup
(``transcriber_store_compare``); ``--accept-loss`` is for an operator who really emptied the store.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import json
import os
import pwd
import shutil
import sqlite3
import stat
import sys
import tempfile
from pathlib import Path

import transcriber_store_common as common
import transcriber_store_compare as compare
from transcriber_store_common import BACKUP_SUBDIR, MANIFEST_NAME, StoreError
from transcriber_store_compare import NONE_MARKER, SUSPECT_MARKER, read_manifest

PARTIAL_SUFFIX = ".partial"
_SCRATCH_PREFIX = ".transcriber-verify-"
_SQLITE_HEADER = b"SQLite format 3\0"


def _inside(path: Path, folder: Path) -> bool:
    return path == folder or folder in path.parents


def _walk(root: Path) -> tuple[list[str], list[str]]:
    """``(folders, files)`` under *root*, relative to it; a link is refused, as what it points to is not copied."""
    folders, files = ["."], []

    def unless_gone(error: OSError) -> None:
        # A folder below the root that was deleted since it was listed is no failure; the root itself is.
        if not isinstance(error, FileNotFoundError) or error.filename == str(root):
            raise error

    for folder, names, leaves in os.walk(root, onerror=unless_gone):
        for name in names + leaves:
            path = Path(folder) / name
            try:
                mode = path.lstat().st_mode
            except FileNotFoundError:
                continue  # deleted while the store is in use; a recording the database names is checked later
            if stat.S_ISLNK(mode):
                raise StoreError(f"{folder} holds a link; what it points to would not be in the backup")
            if stat.S_ISDIR(mode):
                folders.append(str(path.relative_to(root)))
            elif stat.S_ISREG(mode):
                files.append(str(path.relative_to(root)))
    return sorted(folders), sorted(files)


def _refuse_protected(root: Path, protected: list[str]) -> None:
    for folder in map(Path, protected):
        if _inside(folder, root):
            raise StoreError(f"{root} holds the folder {folder}, with more than the transcriber's data; not copied")


def plan_store_parts(places: dict) -> list[dict]:
    """Every place a backup has to read: each store and upload folder that exists, and a database outside them."""
    found = [("store", Path(s["path"])) for s in places["stores"]]
    if places["uploads"]:
        found.append(("uploads", Path(places["uploads"])))
    parts: list[dict] = []
    for kind, root in sorted(found, key=lambda item: len(item[1].parts)):
        if not root.is_dir() or any(_inside(root, p["root"]) for p in parts):
            continue
        _refuse_protected(root, places["protected"])
        parts.append({"kind": kind, "root": root, "source": str(root), "db_name": places["db_name"]})
    database = Path(places["database"]) if places["database"] else None
    if database and database.is_file() and not any(_inside(database, p["root"]) for p in parts):
        alone = {"kind": "database", "root": database.parent, "source": str(database), "db_name": database.name}
        parts.append(alone)
    for number, part in enumerate(parts):
        part["name"] = f"{part['kind']}-{number}"
    return parts


def _listing(part: dict) -> tuple[list[str], list[str]]:
    """What is in *part* now."""
    if part["kind"] == "database":
        return ["."], [part["db_name"]] if (part["root"] / part["db_name"]).is_file() else []
    return _walk(part["root"])


def _is_database(part: dict, name: str) -> bool:
    """A database is told by its first bytes, and the store's own by its name too.

    One a restore set aside as corrupt is copied as the file it is.
    """
    if ".corrupt-" in name:
        return False
    if name == part["db_name"]:
        return True
    with os.fdopen(common.open_file(part["root"] / name, os.O_RDONLY), "rb") as handle:
        return handle.read(len(_SQLITE_HEADER)) == _SQLITE_HEADER


def _size(part: dict) -> int:
    total = 0
    for name in _listing(part)[1]:
        with contextlib.suppress(FileNotFoundError):
            total += (part["root"] / name).lstat().st_size
    return total


def _private_folders(target: Path, name: str) -> None:
    """Make the folders *name* lies in under *target*, each for root only."""
    for parent in reversed(Path(name).parents):
        (target / parent).mkdir(mode=0o700, exist_ok=True)


def _awaits_link(path: str, note: str | None) -> bool:
    """A link handed over and not fetched: its ``.link`` file only appears once the worker has it."""
    if not path.endswith(".link") or not note:
        return False
    try:
        value = json.loads(note)
    except ValueError:
        return False  # it counts as a missing recording, which is reported
    return isinstance(value, dict) and bool(value.get("url"))


def _named_recordings(database: Path) -> list[tuple[str, bool]]:
    """``(path, awaits a link)`` of every recording *database* lists."""
    with contextlib.closing(sqlite3.connect(database)) as db:  # sqlite-defaults: a copy of ours, only read
        columns = {row[1] for row in db.execute("PRAGMA table_info(recordings)")}
        if not columns:
            return []
        noted = "handover" in columns
        query = "SELECT filepath, handover FROM recordings" if noted else "SELECT filepath, NULL FROM recordings"
        return [(path, _awaits_link(path, told)) for path, told in db.execute(query) if path]


def _is_database_now(part: dict, name: str) -> bool:
    """False too for a file that is gone since it was listed."""
    try:
        return _is_database(part, name)
    except FileNotFoundError:
        return False


def _add_database(part: dict, record: dict, target: Path, name: str) -> None:
    """A database that cannot be copied fails the backup, also one that is gone."""
    _private_folders(target, name)
    record["files"][name] = common.copy_database(part["root"] / name, target / name, *part["snapshot"])
    record["named"] += _named_recordings(target / name)


def _copy_databases(parts: list[dict], partial: Path) -> list[dict]:
    """Copy every database of every place, before any file is listed for copying."""
    records = []
    for part in parts:
        target = partial / part["name"]
        target.mkdir(mode=0o700)
        record = {**{key: part[key] for key in ("name", "kind", "source")}, "folders": {}, "files": {}, "named": []}
        for name in _listing(part)[1]:
            if _is_database_now(part, name):
                _add_database(part, record, target, name)
        records.append(record)
    return records


def _side_file_of_copied(name: str, files: dict) -> bool:
    """True for the WAL or journal of a database that was copied through SQLite, which holds what they held."""
    return any(
        name.endswith(suffix) and "rows" in files.get(name.removesuffix(suffix), {}) for suffix in common.SIDE_FILES
    )


def _copy_files(part: dict, record: dict, target: Path) -> None:
    """Copy what is in *part* now, the databases apart; a database that appeared since is copied as one."""
    folders, names = _listing(part)
    for name in names:
        if name in record["files"] or _side_file_of_copied(name, record["files"]):
            continue
        if _is_database_now(part, name):
            _add_database(part, record, target, name)
            continue
        with contextlib.suppress(FileNotFoundError):
            _private_folders(target, name)
            record["files"][name] = common.copy_file(part["root"] / name, target / name)
    for name in folders:
        _private_folders(target, f"{name}/entry")
        with contextlib.suppress(FileNotFoundError):
            record["folders"][name] = stat.S_IMODE(common.mode_of(part["root"] / name))


def _missing_recordings(records: list[dict]) -> tuple[list[str], int]:
    """The recordings a database names that are gone at the source, and how many links still wait to be fetched.

    One that exists but is not copied is an error.
    """
    copied = set()
    for record in records:
        base = Path(record["source"])
        base = base.parent if record["kind"] == "database" else base
        copied |= {str(base / name) for name in record["files"]}
    missing, waiting = [], 0
    for path, link in sorted({named for record in records for named in record.pop("named")}):
        if path in copied or os.path.realpath(path) in copied:
            continue
        if os.path.exists(path):
            raise StoreError(f"a database names a file in {Path(path).parent}, which was not copied")
        if link:
            waiting += 1
        else:
            missing.append(path)
    return missing, waiting


def _not_there(places: dict) -> list[str]:
    """The places a setting names that are gone, as a folder that is not mounted may be."""
    configured = map(Path, places.get("configured", []))
    return [f"{path} is configured but is not there" for path in configured if not path.exists()]


def _write_private(path: Path, text: str) -> None:
    with os.fdopen(common.open_file(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL), "w", encoding="utf-8") as writer:
        writer.write(text)
        writer.flush()
        os.fsync(writer.fileno())


def _judge(dest: Path, reasons: list[str], accept_loss: bool) -> str:
    """Mark the backup suspect for *reasons*, unless the operator accepts the loss."""
    if not reasons:
        return ""
    told = "; ".join(reasons)
    if accept_loss:
        return f"ACCEPTED (transcriber_store_emptied): {told}\n"
    _write_private(dest / SUSPECT_MARKER, f"{told}\n")
    accept = "set transcriber_store_emptied=true"
    return f"SUSPECT: {told}. If this change was deliberate (the store was emptied or replaced), {accept}\n"


def _skipped(dest: Path, gaps: list[str], accept_loss: bool) -> str:
    """Nothing to copy. It is recorded as "no store on this node" only when nothing says there should be one."""
    message = "SKIPPED: no transcriber file was found on this host; nothing to back up"
    if older := compare.older_with_data(dest):
        gaps = [*gaps, f"{older} holds the transcriber's data and this run found none"]
    judged = _judge(dest, gaps, accept_loss)
    if not (dest / SUSPECT_MARKER).exists():
        _write_private(dest / NONE_MARKER, f"{message}\n")
    return judged + message


def _build(parts: list[dict], partial: Path, gaps: list[str]) -> dict:
    """Fill *partial* and write its list: all databases first, then the files."""
    records = _copy_databases(parts, partial)
    for part, record in zip(parts, records):
        _copy_files(part, record, partial / part["name"])
    missing, waiting = _missing_recordings(records)
    for record in [record for record in records if not record["files"]]:
        shutil.rmtree(partial / record["name"])  # our own empty folders
        records.remove(record)
    manifest = {"parts": records, "missing_recordings": missing, "links_not_fetched": waiting, "not_there": gaps}
    _write_private(partial / MANIFEST_NAME, json.dumps(manifest))
    return manifest


def backup(
    places: dict,
    dest: Path,
    min_free_gb: float,
    buffer_percent: float,
    *,
    user: tuple[int, int] | None = None,
    handover: Path | None = None,
    accept_loss: bool = False,
) -> str:
    """Write ``dest/transcriber``; either all of it is there or none of it."""
    parts, gaps = plan_store_parts(places), _not_there(places)
    if not any(_listing(part)[1] for part in parts):
        return _skipped(dest, gaps, accept_loss)
    common.require_space(dest, sum(map(_size, parts)), min_free_gb, buffer_percent)
    snapshot = (user or (os.geteuid(), os.getegid()), handover or Path(tempfile.gettempdir()))
    partial = dest / f"{BACKUP_SUBDIR}{PARTIAL_SUFFIX}"
    partial.mkdir(mode=0o700)
    try:
        manifest = _build([{**part, "snapshot": snapshot} for part in parts], partial, gaps)
        judged = _judge(dest, compare.suspicions(dest, manifest), accept_loss)
        common.fsync_tree(partial)  # all of it is on disk before it gets its name
        partial.rename(dest / BACKUP_SUBDIR)
        common.fsync_path(dest)
    except BaseException:
        shutil.rmtree(partial, ignore_errors=True)  # our own half-written copy, never an earlier backup
        raise
    return judged + _backup_message(manifest)


def _backup_message(manifest: dict) -> str:
    files = sum(len(part["files"]) for part in manifest["parts"])
    sources = ", ".join(part["source"] for part in manifest["parts"])
    message = f"BACKED UP: {files} file(s) from {sources}"
    if gone := manifest["missing_recordings"]:
        listed = f"{BACKUP_SUBDIR}/{MANIFEST_NAME}"
        message += f". WARNING: {len(gone)} recording(s) named by a database are not on disk (see {listed})"
    if waiting := manifest["links_not_fetched"]:
        message += f". {waiting} handed-over link(s) not fetched yet"
    return message


def _verify_part(folder: Path, part: dict, scratch: Path, space: tuple[float, float]) -> list[str]:
    """Every listed file is there unchanged; each database opens in *scratch* with the rows it had."""
    counted = []
    for name, entry in part["files"].items():
        path = folder / common.safe_name(name)
        if not path.is_file() or path.stat().st_size != entry["size"] or common.sha256(path) != entry["sha256"]:
            raise StoreError(f"a file of {part['name']} is missing or has changed since the backup")
        if "rows" not in entry:
            continue
        common.require_space(scratch, entry["size"], *space)
        opened = scratch / "copy.db"
        shutil.copyfile(path, opened)
        if (rows := common.check_database(opened)) != entry["rows"]:
            raise StoreError(f"{part['name']}/{name} holds {rows} rows, the backup listed {entry['rows']}")
        opened.unlink()
        listed = ", ".join(f"{table}={number}" for table, number in rows.items())
        counted.append(f"{part['name']}/{name} [{listed or 'no known table'}]")
    return counted


def verify_store_backup(
    backup_path: Path, min_free_gb: float, buffer_percent: float, allow_missing: bool = False
) -> str:
    """Open each database from a root-only folder beside the backup, which is removed afterwards."""
    manifest = read_manifest(backup_path)
    counted: list[str] = []
    with tempfile.TemporaryDirectory(prefix=_SCRATCH_PREFIX, dir=backup_path.parent) as scratch:
        for part in manifest["parts"]:
            folder = backup_path / BACKUP_SUBDIR / common.safe_name(part["name"])
            counted += _verify_part(folder, part, Path(scratch), (min_free_gb, buffer_percent))
    if not counted:
        raise StoreError("the backup of the transcriber holds no database")
    files = sum(len(part["files"]) for part in manifest["parts"])
    gone = manifest["missing_recordings"]
    message = (
        f"VERIFIED: {len(counted)} database(s) opened and counted, {files} file(s) present and unchanged. "
        f"Rows: {'; '.join(counted)}. Missing recordings: {len(gone)}. "
        f"Links not fetched: {manifest['links_not_fetched']}"
    )
    if gone and not allow_missing:
        raise StoreError(f"recordings are missing from the backup (allow_missing_recordings accepts it). {message}")
    return message


def _arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["backup", "verify"])
    parser.add_argument("--places", help="what the locator printed, base64")
    parser.add_argument("--backup", type=Path, required=True, help="one node backup's folder")
    parser.add_argument("--min-free-gb", type=float, required=True)
    parser.add_argument("--buffer-percent", type=float, required=True)
    parser.add_argument("--service-user", help="backup: the account that reads the databases in use")
    parser.add_argument("--handover-dir", type=Path, help="backup: where that account hands its copy over")
    parser.add_argument("--accept-loss", action="store_true", help="backup: the store really was emptied")
    parser.add_argument("--allow-missing", action="store_true", help="verify a backup that lacks recordings")
    return parser.parse_args(argv)


def _run(args: argparse.Namespace) -> str:
    space = (args.min_free_gb, args.buffer_percent)
    folder = args.backup.resolve()  # the person's path may go through a link; inside it none is followed
    if args.command == "verify":
        return verify_store_backup(folder, *space, allow_missing=args.allow_missing)
    places = json.loads(base64.b64decode(args.places))
    # A host without the backend has nothing to read, and may not have its account.
    known = places["stores"] or places["uploads"] or places["database"]
    account = pwd.getpwnam(args.service_user) if known else None
    return backup(
        places,
        folder,
        *space,
        user=(account.pw_uid, account.pw_gid) if account else None,
        handover=args.handover_dir.resolve(),
        accept_loss=args.accept_loss,
    )


def main(argv: list[str]) -> int:
    args = _arguments(argv)
    return common.report(args.command, lambda: _run(args))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
