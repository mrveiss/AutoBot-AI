# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#19823: uploads are written where the path guard allows, from one key."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from autobot_shared.logging_once import reset_log_once
from services import transcriber_store_transfer as transfer
from transcriber import orchestrator, upload_security


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("TRANSCRIBER_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(upload_security, "_configured_upload_dir", lambda: "")
    return tmp_path / "data"


def test_the_default_is_under_the_transcriber_data_dir(data_dir: Path) -> None:
    assert upload_security.get_upload_base_dir() == (data_dir / "uploads").resolve()


def test_the_configured_key_wins(data_dir: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(upload_security, "_configured_upload_dir", lambda: str(tmp_path / "elsewhere"))
    assert upload_security.get_upload_base_dir() == (tmp_path / "elsewhere").resolve()


def test_a_fixture_written_to_the_upload_dir_passes_the_guard(data_dir: Path) -> None:
    fixture = upload_security.get_upload_base_dir() / "clip.wav"
    fixture.write_bytes(b"RIFF")
    orchestrator._validate_file_path(str(fixture))


def test_contrast_a_file_outside_it_is_refused(data_dir: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.wav"
    outside.write_bytes(b"RIFF")
    with pytest.raises(ValueError):
        orchestrator._validate_file_path(str(outside))


def test_the_startup_sets_the_upload_dir_from_the_one_resolver() -> None:
    root = Path(__file__).resolve().parents[1]
    source = (root / "transcriber" / "store_startup.py").read_text(encoding="utf-8")  # moved out of lifespan
    assert "app.state.transcriber_upload_dir = str(upload_dir)" in source
    assert "upload_dir = get_upload_base_dir()" in source


@pytest.fixture
def scratch_config(tmp_path: Path, monkeypatch):
    """Point the SSOT at a base_dir and a data dir that are different trees (#23511)."""
    monkeypatch.delenv("TRANSCRIBER_DATA_DIR", raising=False)
    monkeypatch.delenv("AUTOBOT_TRANSCRIBER_DB_PATH", raising=False)
    monkeypatch.setattr(upload_security, "_configured_upload_dir", lambda: "")
    reset_log_once()
    monkeypatch.setattr(upload_security.config.path, "base_dir", str(tmp_path / "code"))
    monkeypatch.setattr(upload_security.config.path, "data_dir", str(tmp_path / "state"))
    return tmp_path


def test_the_default_lies_under_the_data_dir_never_under_base_dir(scratch_config: Path) -> None:
    assert upload_security.transcriber_data_dir() == (scratch_config / "state" / "transcriber").resolve()
    assert not upload_security.transcriber_data_dir().is_relative_to(scratch_config / "code")


def test_the_env_override_keeps_winning_over_the_data_dir(scratch_config: Path, monkeypatch) -> None:
    monkeypatch.setenv("TRANSCRIBER_DATA_DIR", str(scratch_config / "elsewhere"))
    assert upload_security.transcriber_data_dir() == (scratch_config / "elsewhere").resolve()


def test_an_unmoved_legacy_store_is_named_and_never_moved(scratch_config: Path, caplog) -> None:
    legacy = scratch_config / "code" / "data" / "transcriber"
    legacy.mkdir(parents=True)
    (legacy / upload_security.TRANSCRIBER_DB_NAME).write_bytes(b"x")
    with caplog.at_level("WARNING"):
        db_path = upload_security.transcriber_db_path()
    assert str(legacy.resolve()) in caplog.text and str(upload_security.transcriber_data_dir()) in caplog.text
    assert (legacy / upload_security.TRANSCRIBER_DB_NAME).read_bytes() == b"x"
    assert db_path == legacy.resolve() / upload_security.TRANSCRIBER_DB_NAME  # read where it is (#23459)


def _legacy_store(scratch_config: Path) -> Path:
    legacy = scratch_config / "code" / "data" / "transcriber"
    legacy.mkdir(parents=True)
    (legacy / upload_security.TRANSCRIBER_DB_NAME).write_bytes(b"x")
    return legacy


def test_the_legacy_warning_is_logged_once_per_process(scratch_config: Path, caplog) -> None:
    _legacy_store(scratch_config)
    with caplog.at_level("WARNING"):
        upload_security._warn_if_legacy_store_unmoved()
        upload_security._warn_if_legacy_store_unmoved()
    assert caplog.text.count("NOT moved automatically") == 1


@pytest.mark.parametrize("override", ["db_path", "upload_dir"])
def test_an_explicit_store_location_silences_the_legacy_warning(
    scratch_config: Path, monkeypatch, caplog, override
) -> None:
    _legacy_store(scratch_config)
    if override == "db_path":
        monkeypatch.setenv("AUTOBOT_TRANSCRIBER_DB_PATH", str(scratch_config / "pinned" / "t.db"))
    else:
        monkeypatch.setattr(upload_security, "_configured_upload_dir", lambda: str(scratch_config / "up"))
    assert upload_security.store_location_overridden() is True
    with caplog.at_level("WARNING"):
        upload_security._warn_if_legacy_store_unmoved()
    assert "NOT moved automatically" not in caplog.text


def test_no_override_means_the_default_location_applies(scratch_config: Path) -> None:
    assert upload_security.store_location_overridden() is False


def _database(store: Path, *, projects: int) -> None:
    store.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(str(store / upload_security.TRANSCRIBER_DB_NAME))) as conn, conn:
        conn.execute("CREATE TABLE projects (id INTEGER PRIMARY KEY)")
        conn.execute("CREATE TABLE recordings (id INTEGER PRIMARY KEY, filepath TEXT NOT NULL)")
        conn.executemany("INSERT INTO projects (id) VALUES (?)", [(i,) for i in range(projects)])


@pytest.mark.parametrize(
    ("old_rows", "new_rows", "expected"),
    [
        (2, None, "old"),  # only the old store
        (None, 2, "new"),  # only the new store
        (None, None, "new"),  # neither
        (2, 0, "old"),  # an empty new database must not hide the old data
        (2, 1, "new"),  # both: the one in use stays
    ],
    ids=["only-old", "only-new", "neither", "both-new-empty", "both-with-data"],
)
def test_one_resolver_chooses_the_store_for_database_and_uploads(scratch_config, old_rows, new_rows, expected) -> None:
    stores = {"old": scratch_config / "code" / "data" / "transcriber", "new": scratch_config / "state" / "transcriber"}
    for name, rows in (("old", old_rows), ("new", new_rows)):
        if rows is not None:
            _database(stores[name], projects=rows)
    chosen = stores[expected].resolve()

    assert upload_security.active_store_dir() == chosen
    assert upload_security.transcriber_db_path() == chosen / upload_security.TRANSCRIBER_DB_NAME
    assert upload_security.get_upload_base_dir() == chosen / "uploads"
    assert (upload_security.split_stores() is not None) == (old_rows == 2 and new_rows == 1)


def test_an_explicit_data_dir_wins_over_an_old_store(scratch_config, monkeypatch) -> None:
    _database(scratch_config / "code" / "data" / "transcriber", projects=2)
    monkeypatch.setenv("TRANSCRIBER_DATA_DIR", str(scratch_config / "pinned"))

    assert upload_security.active_store_dir() == (scratch_config / "pinned").resolve()


def test_a_file_in_the_old_store_passes_the_path_guard_while_it_is_in_use(scratch_config) -> None:
    _database(scratch_config / "code" / "data" / "transcriber", projects=1)
    recording = upload_security.get_user_upload_dir(7) / "a.wav"
    recording.write_bytes(b"audio")

    assert upload_security.validate_upload_path(str(recording), 7) == recording.resolve()
    assert recording.is_relative_to((scratch_config / "code").resolve())


def test_an_approved_copy_takes_what_was_added_to_the_old_store_after_staging(scratch_config) -> None:
    old, new = scratch_config / "code" / "data" / "transcriber", scratch_config / "state" / "transcriber"
    _database(old, projects=1)
    transfer.stage_store(old, new)
    with closing(sqlite3.connect(str(old / upload_security.TRANSCRIBER_DB_NAME))) as conn, conn:
        conn.execute("INSERT INTO projects (id) VALUES (99)")
    assert upload_security.active_store_dir() == old.resolve(), "the old store stays in use until the swap"

    transfer.refresh_staged_store(old, new)
    assert transfer.apply_staged_store(new) is True

    assert upload_security.active_store_dir() == new.resolve()
    with closing(sqlite3.connect(str(new / upload_security.TRANSCRIBER_DB_NAME))) as conn:
        assert conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 2


def test_deleting_the_last_project_does_not_switch_back_to_the_old_store(scratch_config) -> None:
    old, new = scratch_config / "code" / "data" / "transcriber", scratch_config / "state" / "transcriber"
    _database(old, projects=2)
    _database(new, projects=1)
    chosen = upload_security.transcriber_db_path()
    with closing(sqlite3.connect(str(chosen))) as conn, conn:
        conn.execute("DELETE FROM projects")

    assert upload_security.transcriber_db_path() == chosen == new.resolve() / upload_security.TRANSCRIBER_DB_NAME
    assert upload_security.split_stores() is not None, "the data left in the old store is still reported"


def test_an_unreadable_old_store_does_not_stop_the_one_in_use(scratch_config) -> None:
    _legacy_store(scratch_config)
    new = scratch_config / "state" / "transcriber"
    _database(new, projects=1)
    assert upload_security.transcriber_db_path() == new.resolve() / upload_security.TRANSCRIBER_DB_NAME


def test_a_staged_copy_is_never_replaced_with_a_copy_of_another_store(scratch_config) -> None:
    old, new = scratch_config / "code" / "data" / "transcriber", scratch_config / "state" / "transcriber"
    other = scratch_config / "elsewhere" / "transcriber"
    _database(old, projects=1)
    _database(other, projects=5)
    transfer.stage_store(old, new)
    with pytest.raises(transfer.StoreRelocationRefused):
        transfer.refresh_staged_store(other, new)
    assert transfer.is_staged(new)
    assert transfer.apply_staged_store(new) is True


def test_a_new_store_emptied_before_the_choice_was_kept_still_shows_the_old_data(scratch_config, caplog) -> None:
    old, new = scratch_config / "code" / "data" / "transcriber", scratch_config / "state" / "transcriber"
    _database(old, projects=2)
    _database(new, projects=0)
    with caplog.at_level("WARNING"):
        assert upload_security.transcriber_db_path() == old.resolve() / upload_security.TRANSCRIBER_DB_NAME
    assert "NOT moved automatically" in caplog.text
    assert upload_security.emptied_beside_old() is None, "an unused new store is offered the copy instead"
    (new / "uploads").mkdir()
    (new / "uploads" / "left.wav").write_bytes(b"audio")
    assert upload_security.emptied_beside_old() == (old.resolve(), new.resolve())


def test_a_configured_database_path_still_pins_the_upload_dir(scratch_config: Path, monkeypatch) -> None:
    old, new = scratch_config / "code" / "data" / "transcriber", scratch_config / "state" / "transcriber"
    _database(old, projects=1)
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_DB_PATH", str(scratch_config / "db" / "own.db"))
    upload_security.transcriber_db_path()
    _database(new, projects=1)  # what would choose the new store for a process that starts now

    assert upload_security.get_upload_base_dir() == old.resolve() / "uploads"


def test_the_database_and_the_uploads_of_one_process_stay_in_one_store(scratch_config) -> None:
    old, new = scratch_config / "code" / "data" / "transcriber", scratch_config / "state" / "transcriber"
    _database(old, projects=1)
    opened = upload_security.transcriber_db_path().parent
    _database(new, projects=1)  # what would choose the new store for a process that starts now

    assert opened == old.resolve() == upload_security.active_store_dir()
    assert upload_security.get_upload_base_dir() == opened / "uploads"
