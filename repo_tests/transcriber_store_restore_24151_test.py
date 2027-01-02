# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#24151: the transcriber's store is put back only where nothing is stored, and a stopped run can be finished."""

from __future__ import annotations

import base64
import contextlib
import json
import os
import pwd
import sqlite3
import stat
from pathlib import Path

import pytest
from repo_tests._transcriber_store_24151 import back_up, below, folder_entries, make_store, places, rows, tool

_OWNER = (os.getuid(), os.getgid())


class _Killed(BaseException):
    """A run that is stopped from outside."""


def _backed_up(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A backup of a store that is then lost: ``(store, backup, record)``."""
    store = tmp_path / "data" / "transcriber"
    with contextlib.closing(make_store(store, "a.wav")):
        dest, _ = back_up(tmp_path, places(store))
    store.rename(tmp_path / "lost")
    return store, dest, tmp_path / "state" / "record.json"


def _empty_store(store: Path) -> None:
    """What a started backend leaves, with a WAL that must not meet another database."""
    (store / "exports").mkdir(parents=True)
    sqlite3.connect(store / "transcriber.db").close()
    (store / "transcriber.db-wal").write_bytes(b"stale")


def _restore(store: Path, dest: Path, record: Path, **where) -> str:
    return tool("restore").restore(places(store, **where), dest, record, _OWNER, 0, 0)


def _stop_after(monkeypatch, renames: int) -> None:
    """The run dies at rename number *renames*: nothing is undone and nothing is removed."""
    helper, done = tool("restore"), []
    real = helper.common.rename

    def rename(source, target):
        if len(done) == renames:
            raise _Killed
        done.append(source)
        real(source, target)

    monkeypatch.setattr(helper.common, "rename", rename)
    monkeypatch.setattr(helper, "_discard", lambda planned: None)


def test_a_restore_puts_the_store_back_with_its_access_rights(tmp_path: Path) -> None:
    store, dest, record = _backed_up(tmp_path)
    _empty_store(store)
    assert _restore(store, dest, record).startswith("RESTORED:")
    assert rows(store / "transcriber.db") == ["a.wav"]
    assert stat.S_IMODE((store / "uploads" / "a.wav").stat().st_mode) == 0o640
    assert not (store / "transcriber.db-wal").exists()
    aside = store.with_name("transcriber.before-restore")
    assert (aside / "exports").is_dir() and (aside / "transcriber.db-wal").read_bytes() == b"stale"
    assert not store.with_name("transcriber.restoring").exists()


def test_a_database_of_its_own_is_set_aside_with_its_side_files(tmp_path: Path) -> None:
    database = tmp_path / "db" / "own.db"
    database.parent.mkdir()
    with contextlib.closing(sqlite3.connect(database)) as db:
        db.execute("CREATE TABLE projects (name TEXT)")
        db.execute("INSERT INTO projects VALUES ('p')")
        db.commit()
    where = places(database=str(database))
    dest, _ = back_up(tmp_path, where)
    database.unlink()
    sqlite3.connect(database).close()
    for suffix in ("-wal", "-shm", "-journal"):
        Path(f"{database}{suffix}").write_bytes(b"stale")
    tool("restore").restore(where, dest, tmp_path / "state" / "record.json", _OWNER, 0, 0)
    for suffix in ("-wal", "-shm", "-journal"):
        assert not Path(f"{database}{suffix}").exists()
        assert Path(f"{database}.before-restore{suffix}").read_bytes() == b"stale"
    with contextlib.closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 1


@pytest.mark.parametrize("used", ["rows", "other-place"])
def test_a_restore_never_writes_over_a_store(tmp_path: Path, used: str) -> None:
    store, dest, record = _backed_up(tmp_path)
    (tmp_path / "lost").rename(store)
    where = places(store, holds_data=used == "rows")
    if used == "other-place":
        where = places(tmp_path / "another" / "transcriber")
    before = [(path, path.stat().st_mtime_ns) for path in below(store)]
    helper = tool("restore")
    with pytest.raises(helper.StoreError):
        helper.restore(where, dest, record, _OWNER, 0, 0)
    assert [(path, path.stat().st_mtime_ns) for path in below(store)] == before
    assert not store.with_name("transcriber.restoring").exists()


def test_the_relocation_set_aside_name_is_left_free(tmp_path: Path) -> None:
    store, dest, record = _backed_up(tmp_path)
    _empty_store(store)
    store.with_name("transcriber.unused-store").mkdir()
    assert _restore(store, dest, record).startswith("RESTORED:")
    assert folder_entries(store.with_name("transcriber.unused-store")) == []


@pytest.mark.parametrize("name", ["transcriber.before-restore", "transcriber.restoring"])
def test_a_leftover_no_record_explains_refuses(tmp_path: Path, name: str) -> None:
    store, dest, record = _backed_up(tmp_path)
    _empty_store(store)
    store.with_name(name).mkdir()
    with pytest.raises(tool("restore").StoreError, match=name):
        _restore(store, dest, record)
    assert (store / "exports").is_dir() and store.with_name(name).is_dir()


def test_a_failed_swap_is_undone_and_can_be_run_again(tmp_path: Path, monkeypatch) -> None:
    store, dest, record = _backed_up(tmp_path)
    _empty_store(store)
    helper, calls = tool("restore"), []
    real = helper.common.rename

    def fail_second(source, target):
        calls.append(source)
        if len(calls) == 2:
            raise OSError("no")
        real(source, target)

    monkeypatch.setattr(helper.common, "rename", fail_second)
    with pytest.raises(OSError):
        _restore(store, dest, record)
    assert (store / "exports").is_dir()
    assert not store.with_name("transcriber.before-restore").exists()
    assert not store.with_name("transcriber.restoring").exists()
    monkeypatch.undo()
    assert _restore(store, dest, record).startswith("RESTORED:")


def test_a_second_restore_after_a_success_is_refused(tmp_path: Path) -> None:
    store, dest, record = _backed_up(tmp_path)
    _restore(store, dest, record)
    assert _restore(store, dest, record, holds_data=True).startswith("RESTORED (already in place)")
    helper = tool("restore")
    assert helper.close(record) == "CLOSED" and not record.exists()
    with pytest.raises(helper.StoreError, match="already holds data"):
        _restore(store, dest, record, holds_data=True)


def test_a_run_stopped_while_copying_starts_over(tmp_path: Path, monkeypatch) -> None:
    store, dest, record = _backed_up(tmp_path)
    helper = tool("restore")
    real = helper._write_record

    def stop_before_swap(path, entry):
        if entry.get("phase") == "swapping":
            raise _Killed
        real(path, entry)

    monkeypatch.setattr(helper, "_write_record", stop_before_swap)
    monkeypatch.setattr(helper, "_discard", lambda planned: None)
    with pytest.raises(_Killed):
        _restore(store, dest, record)
    assert store.with_name("transcriber.restoring").is_dir() and not store.exists()
    monkeypatch.undo()
    assert _restore(store, dest, record).startswith("RESTORED:")
    assert rows(store / "transcriber.db") == ["a.wav"]


@pytest.mark.parametrize(("renames", "restarted"), [(0, False), (1, False), (1, True)])
def test_a_run_stopped_while_renaming_is_finished(tmp_path: Path, monkeypatch, renames: int, restarted: bool) -> None:
    store, dest, record = _backed_up(tmp_path)
    _empty_store(store)
    _stop_after(monkeypatch, renames)
    with pytest.raises(_Killed):
        _restore(store, dest, record)
    monkeypatch.undo()
    if restarted:
        _empty_store(store)  # a backend that started in between
    assert _restore(store, dest, record).startswith("RESTORED (finished")
    assert rows(store / "transcriber.db") == ["a.wav"]
    assert (store.with_name("transcriber.before-restore") / "exports").is_dir()
    assert store.with_name("transcriber.before-restore-2").is_dir() is restarted


def test_an_interrupted_run_that_cannot_be_finished_prints_the_steps(tmp_path: Path, monkeypatch, capsys) -> None:
    store, dest, record = _backed_up(tmp_path)
    _empty_store(store)
    _stop_after(monkeypatch, 1)
    with pytest.raises(_Killed):
        _restore(store, dest, record)
    monkeypatch.undo()
    _empty_store(store)
    where = places(store)
    where["stores"][0]["unused"] = False  # somebody stored a file since
    helper = tool("restore")
    owner = pwd.getpwuid(os.getuid()).pw_name
    encoded = base64.b64encode(json.dumps(where).encode("utf-8")).decode("ascii")
    args = [f"--record={record}", f"--places={encoded}", f"--backup={dest}", f"--owner={owner}"]
    assert helper.main(["restore", *args, "--min-free-gb=0", "--buffer-percent=0"]) == 1
    printed = capsys.readouterr().out
    assert "by hand" in printed and str(store.with_name("transcriber.restoring")) in printed
    assert (store / "exports").is_dir() and helper.status(record).startswith("HALF-SWAPPED:")
    assert helper.close(record).startswith("KEPT:") and record.exists()
    with pytest.raises(helper.StoreError, match="has to be finished first"):
        helper.may_restore(where, dest.parent / "other", record, 0, 0)


def _unit(name: str, active: str, enabled: str, load: str = "loaded") -> str:
    return f"Id={name}.service\nLoadState={load}\nActiveState={active}\nUnitFileState={enabled}"


def test_every_unit_that_runs_restarts_or_is_enabled_is_stopped(tmp_path: Path) -> None:
    show = "\n\n".join(
        [
            _unit("running", "active", "disabled"),
            _unit("restarting", "activating", "enabled"),
            _unit("starting", "activating", "disabled"),
            _unit("failed-but-enabled", "failed", "enabled"),
            _unit("off", "inactive", "disabled"),
            _unit("stopped-by-hand", "inactive", "enabled"),
            _unit("absent", "inactive", "", load="not-found"),
        ]
    )
    stop, start = tool("restore").planned_services(show)
    assert stop == ["running", "restarting", "starting", "failed-but-enabled", "stopped-by-hand"]
    assert start == ["running", "restarting", "starting", "failed-but-enabled"]


def test_services_an_earlier_run_stopped_are_started_again(tmp_path: Path) -> None:
    helper, record = tool("restore"), tmp_path / "state" / "record.json"
    first = json.loads(helper.note_services(record, _unit("autobot-backend", "active", "disabled")))
    assert first == {"stop": ["autobot-backend"], "start": ["autobot-backend"], "earlier": False}
    again = json.loads(helper.note_services(record, _unit("autobot-backend", "inactive", "disabled")))
    assert again == {"stop": ["autobot-backend"], "start": ["autobot-backend"], "earlier": True}


def test_a_run_that_another_has_taken_over_moves_and_starts_nothing(tmp_path: Path) -> None:
    store, dest, record = _backed_up(tmp_path)
    helper = tool("restore")
    helper.note_services(record, _unit("autobot-backend", "active", "enabled"), "first")
    helper.note_services(record, _unit("autobot-backend", "inactive", "enabled"), "second")
    _empty_store(store)
    with pytest.raises(helper.StoreError, match="taken over"):
        helper.restore(places(store), dest, record, _OWNER, 0, 0, run="first")
    assert (store / "exports").is_dir() and not store.with_name("transcriber.before-restore").exists()
    assert helper.status(record, "first").startswith("SUPERSEDED")
    assert helper.close(record, "first").startswith("KEPT") and record.exists()
    assert helper.restore(places(store), dest, record, _OWNER, 0, 0, run="second").startswith("RESTORED:")
    assert helper.status(record, "second") == "WHOLE"
    assert helper.close(record, "second") == "CLOSED"
    assert helper.status(record, "first").startswith("SUPERSEDED")  # a record that is gone is no leave to go on
    with pytest.raises(helper.StoreError, match="taken over"):
        helper.restore(places(store), dest, record, _OWNER, 0, 0, run="first")
