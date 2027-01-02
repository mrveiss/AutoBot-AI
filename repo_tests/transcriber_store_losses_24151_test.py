# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#24151: a backup that lost something says so, and a restore puts back only what was lost."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sqlite3
from pathlib import Path

import pytest
from repo_tests._transcriber_store_24151 import add_recording, back_up, folder_entries, make_store, places, rows, tool

_OWNER = (os.getuid(), os.getgid())


def _link(db: sqlite3.Connection, folder: Path, name: str, url: str | None = "https://example.invalid/a") -> None:
    note = json.dumps({"url": url} if url else {})
    db.execute("INSERT INTO recordings (filepath, handover) VALUES (?, ?)", (str(folder / "uploads" / name), note))
    db.commit()


def test_a_link_not_fetched_is_counted_apart(tmp_path: Path) -> None:
    store = tmp_path / "data" / "transcriber"
    with contextlib.closing(make_store(store, "a.wav")) as db:
        _link(db, store, "queued.link")
        dest, message = back_up(tmp_path, places(store))
    assert "WARNING" not in message and "1 handed-over link(s) not fetched yet" in message
    assert "Missing recordings: 0. Links not fetched: 1" in tool("archive").verify_store_backup(dest, 0, 0)


def test_a_fetched_file_that_is_gone_is_a_missing_recording(tmp_path: Path) -> None:
    store = tmp_path / "data" / "transcriber"
    with contextlib.closing(make_store(store, "a.wav")) as db:
        _link(db, store, "fetched.mp3")
        _, message = back_up(tmp_path, places(store))
    assert "WARNING: 1" in message


def test_a_link_fetched_during_the_run_does_not_fail_it(tmp_path: Path, monkeypatch) -> None:
    store, helper = tmp_path / "data" / "transcriber", tool("archive")
    real = helper._copy_files
    with contextlib.closing(make_store(store, "a.wav")) as db:
        _link(db, store, "queued.link")

        def fetch_first(*args):
            (store / "uploads" / "queued.mp3").write_bytes(b"fetched")
            return real(*args)

        monkeypatch.setattr(helper, "_copy_files", fetch_first)
        dest, message = back_up(tmp_path, places(store))
    assert message.startswith("BACKED UP:")
    assert (dest / "transcriber" / "store-0" / "uploads" / "queued.mp3").is_file()


def _lose(store: Path, what: str) -> None:
    if what in ("database-gone", "no-database"):
        (store / "transcriber.db").unlink()
        for side in folder_entries(store, "transcriber.db-"):
            (store / side).unlink()
        if what == "database-gone":
            shutil.rmtree(store / "uploads")
            (store / "uploads").mkdir()
    else:
        with contextlib.closing(sqlite3.connect(store / "transcriber.db")) as db:
            db.execute("DELETE FROM recordings")
            db.commit()


@pytest.mark.parametrize("what", ["database-gone", "no-database", "rows-zero", "recording-gone"])
def test_a_loss_since_the_backup_before_is_suspect_until_it_is_accepted(tmp_path: Path, what: str) -> None:
    store, helper = tmp_path / "data" / "transcriber", tool("archive")
    make_store(store, "a.wav").close()
    (store / "keep.txt").write_bytes(b"x")
    back_up(tmp_path, places(store), "node-1")
    if what == "recording-gone":
        (store / "uploads" / "a.wav").unlink()
    else:
        _lose(store, what)
    for node in ("node-2", "node-3"):  # a suspect backup is never what the next one is compared with
        dest, message = back_up(tmp_path, places(store), node)
        assert message.startswith("SUSPECT:") and (dest / "transcriber.SUSPECT").is_file()
        assert (dest / "transcriber" / "store.json").is_file()  # kept
    accepted = tmp_path / "backups" / "node-4"
    accepted.mkdir()
    assert helper.backup(places(store), accepted, 0, 0, accept_loss=True).startswith("ACCEPTED")
    assert not (accepted / "transcriber.SUSPECT").exists()
    assert back_up(tmp_path, places(store), "node-5")[1].startswith("BACKED UP:")


def test_a_recording_lost_in_a_moved_store_is_still_named_as_lost(tmp_path: Path) -> None:
    old, new = tmp_path / "data" / "transcriber", tmp_path / "moved" / "transcriber"
    make_store(old, "a.wav").close()
    back_up(tmp_path, places(old), "node-1")
    new.parent.mkdir()
    old.rename(new)
    with contextlib.closing(sqlite3.connect(new / "transcriber.db")) as db:
        db.execute("UPDATE recordings SET filepath = ?", (str(new / "uploads" / "a.wav"),))
        db.commit()
    (new / "uploads" / "a.wav").unlink()
    _, message = back_up(tmp_path, places(new), "node-2")
    assert "1 recording(s) that node-1 holds are not on disk any more" in message


def test_a_replaced_disk_with_one_new_recording_is_suspect(tmp_path: Path) -> None:
    store = tmp_path / "data" / "transcriber"
    make_store(store, "old.wav").close()
    back_up(tmp_path, places(store), "node-1")
    shutil.rmtree(store)
    make_store(store, "new.wav").close()
    dest, message = back_up(tmp_path, places(store), "node-2")
    assert message.startswith("SUSPECT:") and "transcriber_store_emptied=true" in message
    assert "none of the 1 file(s)" in message and "old.wav" not in message
    assert (dest / "transcriber.SUSPECT").is_file()


def test_another_node_with_the_same_prefix_is_not_compared(tmp_path: Path) -> None:
    store = tmp_path / "data" / "transcriber"
    with contextlib.closing(make_store(store, "a.wav")):
        back_up(tmp_path, places(store), "web-2-100")
    _, message = back_up(tmp_path, places(tmp_path / "nothing"), "web-200")
    assert message.startswith("SKIPPED:")


def test_a_folder_deleted_during_the_walk_does_not_fail_it(tmp_path: Path, monkeypatch) -> None:
    helper = tool("archive")

    def walk(root, onerror):
        onerror(FileNotFoundError(2, "gone", str(tmp_path / "deleted")))
        yield str(root), [], []

    monkeypatch.setattr(helper.os, "walk", walk)
    assert helper._walk(tmp_path) == (["."], [])
    with pytest.raises(FileNotFoundError):
        helper._walk(tmp_path / "deleted")


def test_root_never_opens_the_database_in_use(tmp_path: Path, monkeypatch) -> None:
    store, common = tmp_path / "data" / "transcriber", tool("common")
    make_store(store, "a.wav").close()
    real, opened = sqlite3.connect, []

    def connect(target, *args, **kwargs):
        opened.append(str(target))
        return real(target, *args, **kwargs)

    monkeypatch.setattr(common.sqlite3, "connect", connect)
    entry = common.copy_database(store / "transcriber.db", tmp_path / "copy.db", _OWNER, tmp_path)
    assert entry["rows"]["recordings"] == 1
    assert opened and not any(str(store) in target for target in opened)
    assert not folder_entries(tmp_path, ".transcriber-handover-")


def test_a_hand_over_that_is_not_the_users_own_file_is_refused(tmp_path: Path) -> None:
    common = tool("common")
    (tmp_path / "secret").write_bytes(b"x")
    os.link(tmp_path / "secret", tmp_path / "copy.db")
    with pytest.raises(common.StoreError):
        common._require_own_file(tmp_path / "copy.db", os.getuid())


def _restore(where: dict, dest: Path, tmp_path: Path) -> str:
    return tool("restore").restore(where, dest, tmp_path / "state" / "record.json", _OWNER, 0, 0)


def _damaged(tmp_path: Path) -> tuple[Path, Path]:
    store = tmp_path / "data" / "transcriber"
    with contextlib.closing(make_store(store, "a.wav")):
        dest, _ = back_up(tmp_path, places(store))
    return store, dest


def test_lost_recordings_come_back_and_the_intact_database_stays(tmp_path: Path) -> None:
    store, dest = _damaged(tmp_path)
    with contextlib.closing(sqlite3.connect(store / "transcriber.db")) as db:
        add_recording(db, store, "newer.wav")
    shutil.rmtree(store / "uploads")
    message = _restore(places(store, holds_data=True), dest, tmp_path)
    assert message.startswith("RESTORED:") and "Kept as it is" in message
    assert (store / "uploads" / "a.wav").is_file()
    assert rows(store / "transcriber.db") == ["a.wav", "newer.wav"]


@pytest.mark.parametrize("separate", [False, True])
def test_one_lost_recording_comes_back_beside_those_that_are_there(tmp_path: Path, separate: bool) -> None:
    store = tmp_path / "data" / "transcriber"
    uploads = tmp_path / "data" / "uploads" if separate else store / "uploads"
    with contextlib.closing(make_store(store)) as db:
        uploads.mkdir(parents=True, exist_ok=True)
        for name in ("a.wav", "b.wav"):
            (uploads / name).write_bytes(name.encode())
            db.execute("INSERT INTO recordings (filepath) VALUES (?)", (str(uploads / name),))
        db.commit()
        where = places(store, uploads=str(uploads) if separate else None)
        dest, _ = back_up(tmp_path, where)
    (uploads / "a.wav").unlink()
    (uploads / "b.wav").write_bytes(b"since")
    where["stores"][0].update(holds_data=True, unused=False)
    assert str(uploads / "a.wav") in _restore(where, dest, tmp_path)
    assert (uploads / "a.wav").read_bytes() == b"a.wav"
    assert (uploads / "b.wav").read_bytes() == b"since"
    assert folder_entries(uploads) == ["a.wav", "b.wav"]


@pytest.mark.parametrize("emptied", [False, True])
def test_a_recording_a_person_deleted_stays_away(tmp_path: Path, emptied: bool) -> None:
    store = tmp_path / "data" / "transcriber"
    with contextlib.closing(make_store(store, "a.wav", *([] if emptied else ["b.wav"]))):
        (store / "keep.txt").write_bytes(b"x")
        dest, _ = back_up(tmp_path, places(store))
    with contextlib.closing(sqlite3.connect(store / "transcriber.db")) as db:
        db.execute("DELETE FROM recordings WHERE filepath = ?", (str(store / "uploads" / "a.wav"),))
        db.commit()
    (store / "uploads" / "a.wav").unlink()
    with pytest.raises(tool("restore").StoreError, match="1 backed-up files are not there and no database names"):
        _restore(places(store, holds_data=True), dest, tmp_path)
    assert not (store / "uploads" / "a.wav").exists()


def test_no_single_file_goes_back_when_the_database_in_use_cannot_be_read(tmp_path: Path, monkeypatch) -> None:
    store = tmp_path / "data" / "transcriber"
    with contextlib.closing(make_store(store, "a.wav", "b.wav")):
        dest, _ = back_up(tmp_path, places(store))
    (store / "uploads" / "a.wav").unlink()

    def unreadable(*args):
        raise tool("common").StoreError("locked")

    monkeypatch.setattr(tool("common"), "copy_database", unreadable)
    with pytest.raises(tool("restore").StoreError, match="cannot be read, so no single missing file is put back"):
        _restore(places(store, holds_data=True), dest, tmp_path)
    assert not (store / "uploads" / "a.wav").exists()


def test_a_corrupt_database_is_set_aside_by_date_and_the_recordings_stay(tmp_path: Path) -> None:
    store, dest = _damaged(tmp_path)
    (store / "transcriber.db").write_bytes(b"damaged")
    where = places(store, corrupt=[str(store / "transcriber.db")])
    where["stores"][0]["unused"] = False
    message = _restore(where, dest, tmp_path)
    assert str(store / "transcriber.db") in message
    assert rows(store / "transcriber.db") == ["a.wav"]
    (aside,) = folder_entries(store, "transcriber.db.corrupt-")
    assert (store / aside).read_bytes() == b"damaged"


def test_a_mount_point_is_refused_before_anything_is_written(tmp_path: Path, monkeypatch) -> None:
    store, dest = _damaged(tmp_path)
    shutil.rmtree(store)
    units, helper = tool("units"), tool("restore")
    monkeypatch.setattr(units, "mount_points", lambda: ["/", str(store)])
    with pytest.raises(helper.StoreError, match="mount point"):
        helper.may_restore(places(store), dest, tmp_path / "state" / "record.json", 0, 0)
    assert not store.exists() and not store.with_name("transcriber.restoring").exists()


def test_mount_points_are_read_with_their_spaces(tmp_path: Path, monkeypatch) -> None:
    units, listing = tool("units"), tmp_path / "mountinfo"
    listing.write_text("36 25 8:1 / /mnt/a\\040b rw - ext4 /dev/sda1 rw\n", encoding="utf-8")
    monkeypatch.setattr(units, "_MOUNTS", listing)
    assert units.mount_points() == ["/mnt/a b"]


def test_the_copy_is_on_disk_before_the_record_says_swapping(tmp_path: Path, monkeypatch) -> None:
    store, dest = _damaged(tmp_path)
    shutil.rmtree(store)
    helper, order = tool("restore"), []
    real_sync, real_record = helper.common.fsync_tree, helper._write_record
    monkeypatch.setattr(helper.common, "fsync_tree", lambda root: order.append("synced") or real_sync(root))
    monkeypatch.setattr(
        helper, "_write_record", lambda path, entry: order.append(entry["phase"]) or real_record(path, entry)
    )
    _restore(places(store), dest, tmp_path)
    assert order == ["staging", "synced", "swapping"]


def test_the_backup_is_on_disk_before_it_gets_its_name(tmp_path: Path, monkeypatch) -> None:
    store, common = tmp_path / "data" / "transcriber", tool("common")
    synced, real = [], common.fsync_tree
    monkeypatch.setattr(common, "fsync_tree", lambda root: synced.append(root.name) or real(root))
    with contextlib.closing(make_store(store, "a.wav")):
        back_up(tmp_path, places(store))
    assert synced == ["transcriber.partial"]


def test_a_staged_copy_that_changed_is_not_put_in_place(tmp_path: Path, monkeypatch) -> None:
    store, dest = _damaged(tmp_path)
    shutil.rmtree(store)
    helper = tool("restore")

    class Killed(BaseException):
        pass

    def stop(planned):
        raise Killed

    monkeypatch.setattr(helper, "_swap", stop)
    monkeypatch.setattr(helper, "_discard", lambda planned: None)
    with pytest.raises(Killed):
        _restore(places(store), dest, tmp_path)
    monkeypatch.undo()
    (store.with_name("transcriber.restoring") / "uploads" / "a.wav").write_bytes(b"changed")
    with pytest.raises(helper.StoreError, match="has changed"):
        _restore(places(store), dest, tmp_path)
    assert not store.exists()
