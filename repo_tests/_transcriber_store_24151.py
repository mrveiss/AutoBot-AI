# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Stores made in a temporary folder for the #24151 tests, and the loader of the tool the playbooks send."""

from __future__ import annotations

import contextlib
import importlib
import sqlite3
import sys
from pathlib import Path

import yaml
from repo_tests._paths import repo_root

ANSIBLE = repo_root() / "autobot-slm-backend" / "ansible"
FILES = ANSIBLE / "_shared" / "files"


def tool(job: str):
    """``transcriber_store_<job>`` as the node runs it, with its sibling modules beside it."""
    if str(FILES) not in sys.path:
        sys.path.insert(0, str(FILES))
    return importlib.import_module(f"transcriber_store_{job}")


def ansible_file_text(name: str) -> str:
    return (ANSIBLE / name).read_text(encoding="utf-8")


def tasks(name: str) -> dict[str, dict]:
    """Every task of a playbook or task file by name, with those inside blocks."""
    found: dict[str, dict] = {}

    def walk(items: list) -> None:
        for task in items:
            if "name" in task:
                found[task["name"]] = task
            for key in ("tasks", "block", "rescue", "always"):
                walk(task.get(key, []))

    walk(yaml.safe_load(ansible_file_text(name)))
    return found


def names(name: str) -> list[str]:
    return list(tasks(name))


def folder_entries(folder: Path, prefix: str = "") -> list[str]:
    """The names in a folder a test made, sorted."""
    return sorted(path.name for path in folder.iterdir() if path.name.startswith(prefix))


def below(folder: Path) -> list[Path]:
    """Everything under a folder a test made, sorted."""
    return sorted(folder.rglob("*"))


def make_store(folder: Path, *recordings: str) -> sqlite3.Connection:
    """A store whose rows are still only in the WAL; the open connection is returned so that they stay there."""
    (folder / "uploads").mkdir(parents=True)
    db = sqlite3.connect(folder / "transcriber.db")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA wal_autocheckpoint=0")
    db.execute("CREATE TABLE projects (name TEXT)")
    db.execute("CREATE TABLE recordings (filepath TEXT, handover TEXT)")
    for name in recordings:
        add_recording(db, folder, name)
    db.commit()
    return db


def add_recording(db: sqlite3.Connection, folder: Path, name: str) -> Path:
    audio = folder / "uploads" / name
    audio.write_bytes(name.encode() * 100)
    audio.chmod(0o640)
    db.execute("INSERT INTO recordings (filepath) VALUES (?)", (str(audio),))
    db.commit()
    return audio


def places(*stores: Path, holds_data: bool = False, **more) -> dict:
    listed = [
        {"path": str(path), "active": number == 0, "holds_data": holds_data, "unused": not holds_data}
        for number, path in enumerate(stores)
    ]
    answer = {"db_name": "transcriber.db", "stores": listed, "database": None, "database_has_rows": False}
    return {**answer, "uploads": None, "configured": [], "protected": [], "databases": [], **more}


def rows(database: Path) -> list[str]:
    with contextlib.closing(sqlite3.connect(database)) as db:
        return [Path(row[0]).name for row in db.execute("SELECT filepath FROM recordings ORDER BY filepath")]


def back_up(tmp_path: Path, where: dict, node: str = "node-1") -> tuple[Path, str]:
    dest = tmp_path / "backups" / node
    dest.mkdir(parents=True)
    return dest, tool("archive").backup(where, dest, 0, 0)
