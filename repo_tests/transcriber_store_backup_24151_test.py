# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#24151, #20489: the node backup holds the transcriber's database and recordings, and can be verified.

Runs the tool the playbooks send to a node, on folders made here; no host is reached and no playbook is run.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._transcriber_store_24151 import (
    FILES,
    add_recording,
    ansible_file_text,
    back_up,
    below,
    folder_entries,
    make_store,
    places,
    rows,
    tasks,
    tool,
)


def test_rows_in_the_wal_and_the_recordings_are_copied_for_the_owner_only(tmp_path: Path) -> None:
    store = tmp_path / "data" / "transcriber"
    with contextlib.closing(make_store(store, "a.wav")):
        dest, message = back_up(tmp_path, places(store))
    part = dest / "transcriber" / "store-0"
    assert message.startswith("BACKED UP:")
    assert rows(part / "transcriber.db") == ["a.wav"]
    assert (part / "uploads" / "a.wav").read_bytes() == b"a.wav" * 100
    assert not (part / "transcriber.db-wal").exists()
    for path in [dest / "transcriber", *below(dest / "transcriber")]:
        assert stat.S_IMODE(path.stat().st_mode) & 0o077 == 0, path


def test_the_old_and_the_new_store_are_both_copied(tmp_path: Path) -> None:
    new, old = tmp_path / "data" / "transcriber", tmp_path / "code" / "data" / "transcriber"
    with contextlib.closing(make_store(new, "new.wav")), contextlib.closing(make_store(old, "old.wav")):
        dest, _ = back_up(tmp_path, places(new, old))
    copied = [path.name for path in below(dest / "transcriber") if path.suffix == ".wav"]
    assert copied == ["new.wav", "old.wav"]


@pytest.mark.parametrize("step", ["_copy_databases", "_copy_files"])
def test_an_upload_during_the_run_is_in_the_backup(tmp_path: Path, monkeypatch, step: str) -> None:
    store, helper = tmp_path / "data" / "transcriber", tool("archive")
    real = getattr(helper, step)
    with contextlib.closing(make_store(store, "a.wav")) as db:

        def upload_first(*args):
            if not (store / "uploads" / "late.wav").exists():
                add_recording(db, store, "late.wav")
            return real(*args)

        monkeypatch.setattr(helper, step, upload_first)
        dest, message = back_up(tmp_path, places(store))
    assert message.startswith("BACKED UP:")
    assert (dest / "transcriber" / "store-0" / "uploads" / "late.wav").is_file()


def test_a_deletion_during_the_run_is_a_warning(tmp_path: Path, monkeypatch) -> None:
    store, helper = tmp_path / "data" / "transcriber", tool("archive")
    real = helper._copy_files

    def delete_first(*args):
        (store / "uploads" / "a.wav").unlink()
        return real(*args)

    monkeypatch.setattr(helper, "_copy_files", delete_first)
    with contextlib.closing(make_store(store, "a.wav")):
        dest, message = back_up(tmp_path, places(store))
    assert message.startswith("BACKED UP:") and "WARNING: 1" in message and "a.wav" not in message
    manifest = json.loads((dest / "transcriber" / "store.json").read_text(encoding="utf-8"))
    assert manifest["missing_recordings"] == [str(store / "uploads" / "a.wav")]


def test_a_node_without_a_store_is_recorded_as_such(tmp_path: Path) -> None:
    dest, message = back_up(tmp_path, places(tmp_path / "nothing"))
    assert message.startswith("SKIPPED:")
    assert folder_entries(dest) == ["transcriber.NONE"]


def test_a_skipped_run_is_suspect_when_an_older_backup_holds_the_store(tmp_path: Path) -> None:
    store = tmp_path / "data" / "transcriber"
    with contextlib.closing(make_store(store, "a.wav")):
        back_up(tmp_path, places(store), "node-1")
    dest, message = back_up(tmp_path, places(tmp_path / "not-mounted"), "node-2")
    assert message.startswith("SUSPECT:") and "SKIPPED:" in message
    assert folder_entries(dest) == ["transcriber.SUSPECT"]  # not a node without a store


def test_a_configured_folder_that_is_not_there_is_reported(tmp_path: Path) -> None:
    store, mounted = tmp_path / "data" / "transcriber", tmp_path / "not-mounted"
    with contextlib.closing(make_store(store, "a.wav")):
        _, message = back_up(tmp_path, places(store, uploads=str(mounted), configured=[str(mounted)]))
    assert message.startswith("SUSPECT:") and f"{mounted} is configured but is not there" in message


def test_short_space_fails_and_writes_nothing(tmp_path: Path) -> None:
    store = tmp_path / "data" / "transcriber"
    dest, helper = tmp_path / "backup", tool("archive")
    dest.mkdir()
    with contextlib.closing(make_store(store, "a.wav")):
        with pytest.raises(helper.StoreError, match="not enough space"):
            helper.backup(places(store), dest, 10**9, 20)
    assert folder_entries(dest) == []


@pytest.mark.parametrize("fault", ["corrupt-database", "link", "recording-elsewhere"])
def test_a_copy_that_would_be_partial_fails_and_leaves_nothing(tmp_path: Path, fault: str) -> None:
    store = tmp_path / "data" / "transcriber"
    dest, helper = tmp_path / "backup", tool("archive")
    dest.mkdir()
    (tmp_path / "elsewhere.wav").write_bytes(b"audio")
    with contextlib.closing(make_store(store, "a.wav")) as db:
        if fault == "recording-elsewhere":
            db.execute("INSERT INTO recordings (filepath) VALUES (?)", (str(tmp_path / "elsewhere.wav"),))
            db.commit()
        if fault == "link":
            (store / "uploads" / "b.wav").symlink_to(tmp_path / "elsewhere.wav")
    if fault == "corrupt-database":
        (store / "transcriber.db").write_bytes(b"not a database at all")
    with pytest.raises(helper.StoreError):
        helper.backup(places(store), dest, 0, 0)
    assert folder_entries(dest) == []


def test_a_linked_folder_is_not_followed(tmp_path: Path) -> None:
    (tmp_path / "secret").mkdir()
    (tmp_path / "secret" / "key").write_bytes(b"key")
    (tmp_path / "linked").symlink_to(tmp_path / "secret")
    with pytest.raises(OSError):
        tool("common").copy_file(tmp_path / "linked" / "key", tmp_path / "copy")
    assert not (tmp_path / "copy").exists()


def test_verification_shows_rows_and_sees_a_changed_file(tmp_path: Path) -> None:
    store, helper = tmp_path / "data" / "transcriber", tool("archive")
    with contextlib.closing(make_store(store, "a.wav")):
        dest, _ = back_up(tmp_path, places(store))
    message = helper.verify_store_backup(dest, 0, 0)
    assert message.startswith("VERIFIED: 1 database(s)") and "recordings=1" in message
    assert "Missing recordings: 0" in message
    assert folder_entries(dest.parent) == [dest.name]  # the copies are gone again
    with pytest.raises(helper.StoreError, match="not enough space"):
        helper.verify_store_backup(dest, 10**9, 20)
    (dest / "transcriber" / "store-0" / "uploads" / "a.wav").write_bytes(b"changed")
    with pytest.raises(helper.StoreError, match="missing or has changed"):
        helper.verify_store_backup(dest, 0, 0)


def test_verification_fails_on_a_missing_recording_unless_allowed(tmp_path: Path) -> None:
    store, helper = tmp_path / "data" / "transcriber", tool("archive")
    with contextlib.closing(make_store(store, "a.wav", "b.wav")):
        (store / "uploads" / "b.wav").unlink()
        dest, _ = back_up(tmp_path, places(store))
    with pytest.raises(helper.StoreError, match="allow_missing_recordings"):
        helper.verify_store_backup(dest, 0, 0)
    assert "Missing recordings: 1" in helper.verify_store_backup(dest, 0, 0, allow_missing=True)


def _locate(tmp_path: Path, code: Path, data: Path) -> dict:
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join([str(repo_root() / "autobot-backend"), str(repo_root())]),
        "AUTOBOT_BASE_DIR": str(code),
        "AUTOBOT_DATA_DIR": str(data),
        "TRANSCRIBER_DATA_DIR": "",
        "AUTOBOT_TRANSCRIBER_DB_PATH": "",
        "AUTOBOT_UPLOAD_DIR": "",
    }
    (tmp_path / ".env").write_text("# no setting\n", encoding="utf-8")
    command = [sys.executable, str(FILES / "transcriber_store_locate.py")]
    run = subprocess.run(
        command, env=env, cwd=tmp_path, capture_output=True, encoding="utf-8", check=False, timeout=120
    )
    assert run.returncode == 0, run.stdout + run.stderr
    return {entry["path"]: entry for entry in json.loads(run.stdout.splitlines()[-1])["stores"]}


def test_the_backend_code_names_the_old_store_while_it_is_in_use(tmp_path: Path) -> None:
    code, data = tmp_path / "code", tmp_path / "data"
    make_store(code / "data" / "transcriber", "a.wav").close()
    stores = _locate(tmp_path, code, data)
    assert stores[str(code / "data" / "transcriber")]["active"] is True
    assert str(data / "transcriber") in stores
    assert not (data / "transcriber").exists()  # asking where the store is creates nothing


@pytest.mark.parametrize("table", ["speakers", None])
def test_any_row_in_a_user_table_makes_a_store_used(tmp_path: Path, table: str | None) -> None:
    store = tmp_path / "data" / "transcriber"
    store.mkdir(parents=True)
    with contextlib.closing(sqlite3.connect(store / "transcriber.db")) as db:
        db.execute("CREATE TABLE _schema_migrations (version INTEGER)")
        db.execute("INSERT INTO _schema_migrations VALUES (1)")
        db.execute("CREATE TABLE speakers (id INTEGER PRIMARY KEY AUTOINCREMENT, label TEXT)")
        db.execute("INSERT INTO speakers (label) VALUES ('S1')")
        if table is None:
            db.execute("DELETE FROM speakers")  # only SQLite's own counter is left
        db.commit()
    found = _locate(tmp_path, tmp_path / "code", tmp_path / "data")[str(store)]
    assert found["holds_data"] is (table is not None) and found["unused"] is (table is None)


def test_the_root_parts_never_import_backend_code() -> None:
    sent = tasks("_shared/tasks/transcriber_store_ship.yml")["Transcriber store | Send the tool"]["loop"]
    for name in sent:
        source = (FILES / name).read_text(encoding="utf-8")
        assert "autobot_shared" not in source and "from transcriber." not in source and "from services" not in source
    assert "transcriber_store_locate.py" not in sent
    assert set(sent) == {
        n for n in os.listdir(FILES) if n.startswith(("transcriber_store_", "node_")) and n.endswith(".py")
    } - {"transcriber_store_locate.py"}


def test_the_hand_run_tool_is_documented_as_one() -> None:
    readme = ansible_file_text("README.md")
    assert "Nothing schedules or calls `utils/backup.sh`" in readme
    assert "./utils/restore.sh" not in readme
