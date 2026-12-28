# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#20489: the backup script copies the transcriber's state folder, readable by its owner only.

Runs the script's own functions. ``ssh`` runs the remote command on this machine and ``rsync`` drops the host
from its source, so no host is reached.
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
import stat
import subprocess
from pathlib import Path

import pytest
from repo_tests._paths import repo_root

_UTILS = repo_root() / "autobot-slm-backend" / "ansible" / "utils"
_HARNESS = """
set -euo pipefail
log() { echo "$*"; }
ssh() { shift; bash -c "$1"; }
rsync() { local args=("$@"); args[-2]="${args[-2]#*:}"; command rsync "${args[@]}"; }
source "$1"
shift
"$@"
"""


def _run(tmp_path: Path, *call: object, prelude: str = "") -> subprocess.CompletedProcess:
    env = {
        **os.environ,
        "ANSIBLE_DIR": str(_UTILS.parent),
        "_INSTALL_ROOT": str(tmp_path / "install"),
        "BACKEND_HOST": "backend.invalid",
    }
    harness = _HARNESS.replace("shift\n", f"shift\n{prelude}\n")
    argv = ["bash", "-c", harness, "harness", str(_UTILS / "backup-transcriber.sh"), *map(str, call)]
    return subprocess.run(argv, env=env, capture_output=True, text=True, check=False, timeout=60)


def test_the_database_and_recordings_are_copied_owner_only(tmp_path: Path) -> None:
    source, target = tmp_path / "state", tmp_path / "backup" / "transcriber"
    (source / "uploads").mkdir(parents=True)
    (source / "uploads" / "call.wav").write_bytes(b"RIFF")
    with contextlib.closing(sqlite3.connect(source / "transcriber.db")) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE recording (name TEXT)")
        db.execute("INSERT INTO recording VALUES ('call.wav')")
        db.commit()
        # run while the database is open, as on a running host
        result = _run(tmp_path, "backup_transcriber_store", source, target)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (target / "uploads" / "call.wav").read_bytes() == b"RIFF"
    with contextlib.closing(sqlite3.connect(target / "transcriber.db")) as copy:
        assert copy.execute("SELECT name FROM recording").fetchall() == [("call.wav",)]
    for path in [target, *target.rglob("*")]:
        assert not stat.S_IMODE(path.stat().st_mode) & 0o077, path


def test_a_host_with_no_transcriber_folder_is_not_a_failure(tmp_path: Path) -> None:
    target = tmp_path / "backup" / "transcriber"

    result = _run(tmp_path, "backup_transcriber_store", tmp_path / "absent", target)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "No transcriber data at" in result.stdout
    assert not target.exists()


def test_a_folder_that_cannot_be_looked_at_is_not_reported_as_absent(tmp_path: Path) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o000)
    try:
        result = _run(tmp_path, "backup_transcriber_store", locked / "state", tmp_path / "backup")
    finally:
        locked.chmod(0o700)

    # root can look into any folder, so to root it really is absent
    assert result.returncode == (0 if os.geteuid() == 0 else 1), result.stdout + result.stderr


@pytest.mark.parametrize(
    ("snapshot", "kept_aside"),
    [
        (":", False),  # nothing arrived
        ("printf '0\\n'", False),  # an empty copy
        ("printf '100\\nabc'", True),  # cut short
        ("printf '40\\nnot a database, and longer than a header'", True),  # complete, and fails the check
    ],
    ids=["nothing", "empty", "cut", "unsound"],
)
def test_an_incomplete_or_unsound_copy_fails(tmp_path: Path, snapshot: str, kept_aside: bool) -> None:
    source, target = tmp_path / "state", tmp_path / "backup"
    source.mkdir()
    with contextlib.closing(sqlite3.connect(source / "transcriber.db")) as db:
        db.execute("CREATE TABLE recording (name TEXT)")

    result = _run(
        tmp_path, "backup_transcriber_store", source, target, prelude=f"_remote_sqlite_snapshot() {{ {snapshot}; }}"
    )

    assert result.returncode == 1, result.stdout + result.stderr
    assert not (target / "transcriber.db").exists()
    assert (target / "transcriber.db.failed-check").exists() is kept_aside


def test_a_folder_name_with_a_quote_and_a_space_is_copied_as_it_is(tmp_path: Path) -> None:
    source, target = tmp_path / "it's a store", tmp_path / "backup"
    source.mkdir()
    (source / "a.wav").write_bytes(b"RIFF")
    with contextlib.closing(sqlite3.connect(source / "transcriber.db")) as db:
        db.execute("CREATE TABLE recording (name TEXT)")

    result = _run(tmp_path, "backup_transcriber_store", source, target)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (target / "a.wav").is_file() and (target / "transcriber.db").is_file()


def test_a_missing_environment_file_is_said(tmp_path: Path) -> None:
    # the default data folder is moved into the temporary one, so no real store on the runner is read
    prelude = f"_BACKEND_DATA_DIR={tmp_path / 'data'}"

    result = _run(tmp_path, "backup_transcriber_data", tmp_path / "backup", prelude=prelude)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "No " in result.stdout and "autobot-backend/.env on the backend" in result.stdout


def _store(folder: Path, name: str) -> None:
    folder.mkdir(parents=True)
    (folder / name).write_bytes(b"RIFF")


def test_the_folders_the_host_names_are_the_ones_copied(tmp_path: Path) -> None:
    out = tmp_path / "backup"
    backend = tmp_path / "install" / "autobot-backend"
    _store(tmp_path / "chosen", "a.wav")
    _store(backend / "uploads-elsewhere", "b.wav")
    with contextlib.closing(sqlite3.connect(tmp_path / "elsewhere.db")) as db:
        db.execute("CREATE TABLE recording (name TEXT)")
    (backend / ".env").write_text(
        f"SECRET=not-read\nTRANSCRIBER_DATA_DIR={tmp_path / 'chosen'}\n"
        f'AUTOBOT_TRANSCRIBER_DB_PATH="{tmp_path / "elsewhere.db"}"\nAUTOBOT_UPLOAD_DIR=uploads-elsewhere\n',
        encoding="utf-8",
    )

    result = _run(tmp_path, "backup_transcriber_data", out)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (out / "transcriber" / "a.wav").is_file()
    assert (out / "transcriber-uploads" / "b.wav").is_file()
    assert (out / "transcriber-db" / "transcriber.db").is_file()
    assert not (out / "transcriber-legacy").exists()


def test_without_a_chosen_folder_both_default_places_are_copied(tmp_path: Path) -> None:
    out = tmp_path / "backup"
    backend = tmp_path / "install" / "autobot-backend"
    _store(tmp_path / "data" / "transcriber", "new.wav")
    _store(backend / "data" / "transcriber", "old.wav")
    (backend / ".env").write_text(f"AUTOBOT_DATA_DIR={tmp_path / 'data'}\n", encoding="utf-8")

    result = _run(tmp_path, "backup_transcriber_data", out)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (out / "transcriber" / "new.wav").is_file()
    assert (out / "transcriber-legacy" / "old.wav").is_file()


def test_the_backup_script_calls_it() -> None:
    script = (_UTILS / "backup.sh").read_text(encoding="utf-8")

    assert 'source "$SCRIPT_DIR/backup-transcriber.sh"' in script
    assert 'backup_transcriber_data "$data_backup_dir" || failed=1' in script


def test_a_database_name_that_reads_as_an_address_is_copied_as_the_file_it_is(tmp_path: Path) -> None:
    named, other = tmp_path / "calls%20old.db", tmp_path / "calls old.db"
    for path in (named, other):
        with contextlib.closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE recording (name TEXT)")
            db.execute("INSERT INTO recording VALUES (?)", (path.name,))
            db.commit()

    result = _run(tmp_path, "_backup_transcriber_database", named, tmp_path / "backup")

    assert result.returncode == 0, result.stdout + result.stderr
    with contextlib.closing(sqlite3.connect(tmp_path / "backup" / "transcriber.db")) as copy:
        assert copy.execute("SELECT name FROM recording").fetchall() == [("calls%20old.db",)]


def test_an_answer_that_is_none_of_the_expected_ones_is_a_failure(tmp_path: Path) -> None:
    prelude = "_transcriber_store_state() { printf 'welcome\\ndatabase\\n'; }"

    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "call.wav").write_bytes(b"RIFF")  # without the check this is copied and reported as done

    result = _run(tmp_path, "backup_transcriber_store", tmp_path / "state", tmp_path / "backup", prelude=prelude)

    assert result.returncode == 1, result.stdout + result.stderr


def test_an_environment_file_that_cannot_be_reached_is_not_reported_as_missing(tmp_path: Path) -> None:
    backend, locked = tmp_path / "install" / "autobot-backend", tmp_path / "locked"
    backend.mkdir(parents=True)
    locked.mkdir()
    (locked / "env").write_text("TRANSCRIBER_DATA_DIR=/elsewhere\n", encoding="utf-8")
    (backend / ".env").symlink_to(locked / "env")
    locked.chmod(0o000)
    try:
        prelude = f"_BACKEND_DATA_DIR={tmp_path / 'data'}"
        result = _run(tmp_path, "backup_transcriber_data", tmp_path / "backup", prelude=prelude)
    finally:
        locked.chmod(0o700)

    if os.geteuid() != 0:  # root reaches it, and then reads it
        assert result.returncode == 1, result.stdout + result.stderr
        assert "Could not read" in result.stdout


def test_a_link_that_leads_nowhere_is_not_reported_as_absent(tmp_path: Path) -> None:
    (tmp_path / "state").symlink_to(tmp_path / "gone")

    result = _run(tmp_path, "backup_transcriber_store", tmp_path / "state", tmp_path / "backup")

    assert result.returncode == 1, result.stdout + result.stderr


_APP_DATA = """
set -euo pipefail
log() { echo "$*"; }
rsync() { :; }
backup_transcriber_data() { return 1; }
eval "$(sed -n '/^backup_app_data() {/,/^}/p' "$1")"
backup_app_data "$2"
"""


def test_the_application_data_is_not_reported_as_completed_when_a_part_failed(tmp_path: Path) -> None:
    hosts = {f"{name}_HOST": "h.invalid" for name in ("FRONTEND", "BACKEND", "DATABASE", "AIML", "BROWSER")}
    argv = ["bash", "-c", _APP_DATA, "harness", str(_UTILS / "backup.sh"), str(tmp_path)]

    result = subprocess.run(argv, env={**os.environ, **hosts}, capture_output=True, text=True, check=False, timeout=60)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "Application data backup completed" not in result.stdout
