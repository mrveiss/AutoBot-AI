# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#24204: the backup script copies the folder the backend role stores its data in, readable by its owner only.

Runs the script's own functions. ``ssh`` runs the remote command on this machine and ``rsync`` drops the host
from its source, so no host is reached.
"""

from __future__ import annotations

import contextlib
import os
import re
import sqlite3
import stat
import subprocess
from pathlib import Path

import pytest
import yaml
from repo_tests._paths import repo_root

_ANSIBLE = repo_root() / "autobot-slm-backend" / "ansible"
_UTILS = _ANSIBLE / "utils"
_ROLE = _ANSIBLE / "roles" / "backend"
_HARNESS = """
set -euo pipefail
log() { echo "$*"; }
ssh() { shift; bash -c "$1"; }
rsync() { local args=("$@"); args[-2]="${args[-2]#*:}"; command rsync "${args[@]}"; }
source "$1"
shift
"$@"
"""


def _run(tmp_path: Path, *call: object, prelude: str = "", aiml: str = "other") -> subprocess.CompletedProcess:
    env = {
        **os.environ,
        "ANSIBLE_DIR": str(_ANSIBLE),
        "_INSTALL_ROOT": str(tmp_path / "install"),
        "BACKEND_HOST": "backend.invalid",
        "AIML_HOST": "backend.invalid" if aiml == "same" else "aiml.invalid",
    }
    harness = _HARNESS.replace("shift\n", f"shift\n{prelude}\n")
    argv = ["bash", "-c", harness, "harness", str(_UTILS / "backup-backend-data.sh"), *map(str, call)]
    return subprocess.run(argv, env=env, capture_output=True, text=True, check=False, timeout=60)


def _settings(tmp_path: Path, *lines: str) -> None:
    folder = tmp_path / "install" / "autobot-backend"
    (folder / "data").mkdir(parents=True, exist_ok=True)
    (folder / ".env").write_text("\n".join(["OTHER_VALUE=not-read", *lines]) + "\n", encoding="utf-8")


def _database(path: Path, row: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE entry (name TEXT)")
        db.execute("INSERT INTO entry VALUES (?)", (row,))
        db.commit()


def _rows(path: Path) -> list[tuple]:
    with contextlib.closing(sqlite3.connect(path)) as db:
        return db.execute("SELECT name FROM entry").fetchall()


def _role_folders() -> set[str]:
    """The folders below ``backend_data_dir`` that the role's tasks create, and the one for workspaces."""
    tasks = (_ROLE / "tasks" / "main.yml").read_text(encoding="utf-8")
    named = re.findall(r'path: "\{\{ backend_data_dir \}\}/([\w-]+)"', tasks)
    workspaces = yaml.safe_load((_ROLE / "defaults" / "main.yml").read_text(encoding="utf-8"))["backend_workspaces_dir"]
    return {*named, workspaces.removeprefix("{{ backend_data_dir }}/")}


def _role_layout(data: Path) -> None:
    """The role's folders with a file in each, and the databases and keys the backend writes beside them."""
    for name in _role_folders():
        (data / name / "inner").mkdir(parents=True)
        (data / name / "inner" / "file.txt").write_text(name, encoding="utf-8")
    for name in ("conversation_files.db", "chromadb/chroma.sqlite3"):
        _database(data / name, name)
    (data / "secrets.key").write_text("not a real one", encoding="utf-8")


def test_the_layout_of_the_role_is_known() -> None:
    assert {"conversation_files", "service-keys", "workspaces"} <= _role_folders()


def test_everything_the_role_stores_is_copied_except_the_keys(tmp_path: Path) -> None:
    data, out = tmp_path / "state", tmp_path / "backup"
    _role_layout(data)
    _settings(tmp_path, f'AUTOBOT_DATA_DIR="{data}"')

    result = _run(tmp_path, "backup_backend_data", out)

    assert result.returncode == 0, result.stdout + result.stderr
    copy = out / "backend"
    copied = [copy]
    for name in _role_folders() - {"service-keys"}:
        assert (copy / name / "inner" / "file.txt").read_text(encoding="utf-8") == name
        copied += [copy / name, copy / name / "inner", copy / name / "inner" / "file.txt"]
    for name in ("conversation_files.db", "chromadb/chroma.sqlite3"):
        assert _rows(copy / name) == [(name,)]
        copied += [copy / name, (copy / name).parent]
    assert not (copy / "service-keys").exists() and not (copy / "secrets.key").exists()
    assert "secrets.key" in result.stdout, "the operator is told what is missing"
    for path in copied:
        assert not stat.S_IMODE(path.stat().st_mode) & 0o077, path


def test_a_database_in_use_is_copied_with_its_last_rows(tmp_path: Path) -> None:
    data, out = tmp_path / "state", tmp_path / "backup"
    _database(data / "conversation_files.db", "old")
    _settings(tmp_path, f"AUTOBOT_DATA_DIR={data}")
    with contextlib.closing(sqlite3.connect(data / "conversation_files.db")) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("INSERT INTO entry VALUES ('new')")
        db.commit()
        assert (data / "conversation_files.db-wal").stat().st_size, "the new row is still only in the log"
        result = _run(tmp_path, "backup_backend_data", out)

    assert result.returncode == 0, result.stdout + result.stderr
    assert _rows(out / "backend" / "conversation_files.db") == [("old",), ("new",)]
    assert not (out / "backend" / "conversation_files.db-wal").exists()


def test_a_file_of_a_user_is_copied_and_never_opened(tmp_path: Path) -> None:
    """It begins like a database and is none; opened as one it would fail the whole backup."""
    data, out = tmp_path / "state", tmp_path / "backup"
    upload = data / "conversation_files" / "upload.db"
    upload.parent.mkdir(parents=True)
    upload.write_bytes(b"SQLite format 3\0 and nothing else")
    _settings(tmp_path, f"AUTOBOT_DATA_DIR={data}")

    result = _run(tmp_path, "backup_backend_data", out)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (out / "backend" / "conversation_files" / "upload.db").read_bytes() == upload.read_bytes()


def test_folders_with_a_setting_of_their_own_are_copied_too(tmp_path: Path) -> None:
    data, out = tmp_path / "state", tmp_path / "backup"
    data.mkdir()
    for name in ("files here", "rooms"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "a.txt").write_text(name, encoding="utf-8")
    _database(tmp_path / "elsewhere.db", "row")
    _settings(
        tmp_path,
        f"AUTOBOT_DATA_DIR={data}/",
        f"AUTOBOT_STORAGE_DIR={tmp_path / 'files here'}",
        f"AUTOBOT_WORKSPACES_DIR={tmp_path / 'rooms'}",
        f"AUTOBOT_DB_PATH={tmp_path / 'elsewhere.db'}",
    )

    result = _run(tmp_path, "backup_backend_data", out)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (out / "backend-conversation_files" / "a.txt").is_file()
    assert (out / "backend-workspaces" / "a.txt").is_file()
    assert _rows(out / "backend-database" / "conversation_files.db") == [("row",)]


def test_the_transcriber_places_with_a_setting_of_their_own_are_copied_too(tmp_path: Path) -> None:
    """#20489: the store's database is copied as a database, and what lies inside the store only once."""
    data, store, out = tmp_path / "state", tmp_path / "calls", tmp_path / "backup"
    data.mkdir()
    for folder in (store / "uploads", tmp_path / "recordings"):
        folder.mkdir(parents=True)
        (folder / "call.wav").write_bytes(b"RIFF")
    _database(store / "transcriber.db", "in the store")
    _database(tmp_path / "elsewhere.db", "elsewhere")
    named = [f"AUTOBOT_DATA_DIR={data}", f"TRANSCRIBER_DATA_DIR={store}"]
    _settings(tmp_path, *named, f"AUTOBOT_UPLOAD_DIR={store / 'uploads'}")
    with contextlib.closing(sqlite3.connect(store / "transcriber.db")) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("INSERT INTO entry VALUES ('new')")
        db.commit()
        inside = _run(tmp_path, "backup_backend_data", out)

    assert inside.returncode == 0, inside.stdout + inside.stderr
    assert _rows(out / "backend-transcriber" / "transcriber.db") == [("in the store",), ("new",)]
    assert (out / "backend-transcriber" / "uploads" / "call.wav").is_file()
    assert not (out / "backend-transcriber-uploads").exists()

    _settings(
        tmp_path,
        *named,
        f"AUTOBOT_UPLOAD_DIR={tmp_path / 'recordings'}",
        f"AUTOBOT_TRANSCRIBER_DB_PATH={tmp_path / 'elsewhere.db'}",
    )
    outside = _run(tmp_path, "backup_backend_data", out)

    assert outside.returncode == 0, outside.stdout + outside.stderr
    assert (out / "backend-transcriber-uploads" / "call.wav").is_file()
    assert _rows(out / "backend-database" / "transcriber.db") == [("elsewhere",)]


def test_a_folder_that_holds_the_transcribers_is_copied_without_it(tmp_path: Path) -> None:
    data, store, out = tmp_path / "state", tmp_path / "shared" / "calls", tmp_path / "backup"
    data.mkdir()
    _database(store / "transcriber.db", "row")
    (tmp_path / "shared" / "a.txt").write_text("a", encoding="utf-8")
    _settings(
        tmp_path,
        f"AUTOBOT_DATA_DIR={data}",
        f"TRANSCRIBER_DATA_DIR={store}",
        f"AUTOBOT_STORAGE_DIR={tmp_path / 'shared'}",
    )

    result = _run(tmp_path, "backup_backend_data", out)

    assert result.returncode == 0, result.stdout + result.stderr
    assert _rows(out / "backend-transcriber" / "transcriber.db") == [("row",)]
    assert os.listdir(out / "backend-conversation_files") == ["a.txt"]


def test_the_configured_database_in_a_store_elsewhere_is_copied_as_a_database(tmp_path: Path) -> None:
    data, store, out = tmp_path / "state", tmp_path / "calls", tmp_path / "backup"
    data.mkdir()
    database = store / "workspaces" / "chat.db"
    _database(database, "old")
    _settings(tmp_path, f"AUTOBOT_DATA_DIR={data}", f"TRANSCRIBER_DATA_DIR={store}", f"AUTOBOT_DB_PATH={database}")
    with contextlib.closing(sqlite3.connect(database)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("INSERT INTO entry VALUES ('new')")
        db.commit()
        result = _run(tmp_path, "backup_backend_data", out)

    assert result.returncode == 0, result.stdout + result.stderr
    copy = out / "backend-transcriber" / "workspaces" / "chat.db"
    # Before the copy is opened: closing it removes a log beside it.
    assert not copy.with_name("chat.db-wal").exists()
    assert _rows(copy) == [("old",), ("new",)]


def test_a_parent_step_after_a_link_is_followed_as_the_backend_does(tmp_path: Path) -> None:
    data, out = tmp_path / "state", tmp_path / "backup"
    (tmp_path / "disk" / "inner").mkdir(parents=True)
    data.mkdir()
    (tmp_path / "alias").symlink_to(tmp_path / "disk" / "inner")
    for folder, text in ((tmp_path / "disk" / "calls", "right"), (tmp_path / "calls", "wrong")):
        folder.mkdir()
        (folder / "a.txt").write_text(text, encoding="utf-8")
    _settings(tmp_path, f"AUTOBOT_DATA_DIR={data}", f"TRANSCRIBER_DATA_DIR={tmp_path}/alias/../calls")

    result = _run(tmp_path, "backup_backend_data", out)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (out / "backend-transcriber" / "a.txt").read_text(encoding="utf-8") == "right"


@pytest.mark.parametrize("there", [True, False])
def test_a_place_in_the_data_folder_that_is_not_there_is_said(tmp_path: Path, there: bool) -> None:
    """Said, not failed: the role names places there that are made at their first use."""
    data = tmp_path / "state"
    data.mkdir()
    if there:
        _database(data / "chat.db", "row")
    _settings(tmp_path, f"AUTOBOT_DATA_DIR={data}", f"AUTOBOT_DB_PATH={data / 'chat.db'}")

    result = _run(tmp_path, "backup_backend_data", tmp_path / "backup")

    assert result.returncode == 0, result.stdout + result.stderr
    assert ("AUTOBOT_DB_PATH is" in result.stdout and "was not found" in result.stdout) is not there


def test_the_chats_and_databases_beside_the_code_are_copied_too(tmp_path: Path) -> None:
    """Their paths are relative (``data/chats``), so they are under the service's working directory."""
    data, out = tmp_path / "state", tmp_path / "backup"
    data.mkdir()
    relative = "data/conversation_files"
    _settings(tmp_path, f"AUTOBOT_DATA_DIR={data}", f"AUTOBOT_STORAGE_DIR={relative}")
    beside = tmp_path / "install" / "autobot-backend" / "data"
    for name in ("chats", "conversation_files", "service-keys"):
        (beside / name).mkdir()
        (beside / name / "a.txt").write_text(name, encoding="utf-8")
    _database(beside / "agent_memory.db", "row")

    result = _run(tmp_path, "backup_backend_data", out)

    assert result.returncode == 0, result.stdout + result.stderr
    copy = out / "backend-code-data"
    assert (copy / "chats" / "a.txt").is_file() and (copy / "conversation_files" / "a.txt").is_file()
    assert _rows(copy / "agent_memory.db") == [("row",)]
    assert not (copy / "service-keys").exists() and not (out / "backend-conversation_files").exists()


def test_a_folder_setting_that_holds_the_data_folder_never_copies_the_keys(tmp_path: Path) -> None:
    data, out = tmp_path / "all" / "state", tmp_path / "backup"
    data.mkdir(parents=True)
    (data / "secrets.key").write_text("not a real one", encoding="utf-8")
    _settings(tmp_path, f"AUTOBOT_DATA_DIR={data}", f"AUTOBOT_STORAGE_DIR={data}")
    assert _run(tmp_path, "backup_backend_data", out).returncode == 0

    _settings(tmp_path, f"AUTOBOT_DATA_DIR={data}", f"AUTOBOT_STORAGE_DIR={tmp_path / 'other' / '..' / 'all'}")
    result = _run(tmp_path, "backup_backend_data", out)

    assert result.returncode == 1 and "holds a data folder" in result.stdout, result.stdout + result.stderr
    assert set(os.listdir(out)) <= {"backend", "backend-code-data"}, "the folder with the keys in it was copied"
    assert not any((out / copy / "secrets.key").exists() for copy in os.listdir(out))


def test_a_setting_written_with_export_or_spaces_is_read(tmp_path: Path) -> None:
    data, out = tmp_path / "state", tmp_path / "backup"
    data.mkdir()
    (data / "a.txt").write_text("a", encoding="utf-8")
    _settings(tmp_path, f"  export AUTOBOT_DATA_DIR = '{data}'  ")

    result = _run(tmp_path, "backup_backend_data", out)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (out / "backend" / "a.txt").is_file()


@pytest.mark.parametrize("setting", ["AUTOBOT_DB_PATH", "AUTOBOT_TRANSCRIBER_DB_PATH"])
def test_the_configured_database_in_a_folder_of_users_is_copied_as_a_database(tmp_path: Path, setting: str) -> None:
    data, out = tmp_path / "state", tmp_path / "backup"
    database = data / "workspaces" / "chat.db"
    _database(database, "old")
    _settings(tmp_path, f"AUTOBOT_DATA_DIR={data}", f"{setting}={database}")
    with contextlib.closing(sqlite3.connect(database)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("INSERT INTO entry VALUES ('new')")
        db.commit()
        result = _run(tmp_path, "backup_backend_data", out)

    assert result.returncode == 0, result.stdout + result.stderr
    # Before the copy is opened: closing it removes a log beside it.
    assert not (out / "backend" / "workspaces" / "chat.db-wal").exists()
    assert _rows(out / "backend" / "workspaces" / "chat.db") == [("old",), ("new",)]


@pytest.mark.parametrize("where", [".", "data/state"], ids=["above the code data", "inside the code data"])
def test_what_is_left_out_is_left_out_at_every_place(tmp_path: Path, where: str) -> None:
    backend, out = tmp_path / "install" / "autobot-backend", tmp_path / "backup"
    data = backend / where
    _settings(tmp_path, f"AUTOBOT_DATA_DIR={data}")
    left_out = ("service-keys", "security/sso_keys", "cores")
    for folder in {data, backend / "data"}:
        for name in (*left_out, "chats"):
            (folder / name).mkdir(parents=True)
            (folder / name / "a.txt").write_text("a", encoding="utf-8")
        (folder / "secrets.key").write_text("not a real one", encoding="utf-8")

    result = _run(tmp_path, "backup_backend_data", out)

    assert result.returncode == 0, result.stdout + result.stderr
    others = ("backend/data",) if where == "." else ("backend-code-data", "backend-code-data/state")
    for copy in ("backend", *others):
        assert (out / copy / "chats" / "a.txt").is_file()
        assert not {"service-keys", "cores", "secrets.key", ".env"} & set(os.listdir(out / copy))
        assert not (out / copy / "security" / "sso_keys").exists()


def test_what_is_left_out_is_left_out_in_the_default_folder_too(tmp_path: Path) -> None:
    data, out = tmp_path / "all", tmp_path / "backup"
    default = data / "state"
    for name in ("service-keys", "security/sso_keys", "chats"):
        (default / name).mkdir(parents=True)
        (default / name / "a.txt").write_text("a", encoding="utf-8")
    _settings(tmp_path, f"AUTOBOT_DATA_DIR={data}")

    result = _run(tmp_path, "backup_backend_data", out, prelude=f"_BACKEND_DATA_DIR={default}")

    copy = out / "backend" / "state"
    assert result.returncode == 0, result.stdout + result.stderr
    assert (copy / "chats" / "a.txt").is_file()
    assert not (copy / "service-keys").exists() and not (copy / "security" / "sso_keys").exists()


@pytest.mark.parametrize("setting", ["AUTOBOT_DATA_DIR", "AUTOBOT_STORAGE_DIR", "TRANSCRIBER_DATA_DIR"])
def test_the_top_folder_is_compared_like_any_other(tmp_path: Path, setting: str) -> None:
    # Stand-ins that copy nothing: a comparison that is wrong here would otherwise read this whole machine.
    copies = 'echo "COPIED $1"; }'
    prelude = f"_backup_backend_folder() {{ {copies}\n_copy_backend_files() {{ {copies}"
    _settings(tmp_path, f"{setting}=/")

    result = _run(tmp_path, "backup_backend_data", tmp_path / "backup", prelude=prelude)

    assert result.returncode == 1 and f"{setting} is /, " in result.stdout, result.stdout + result.stderr
    assert "COPIED /" not in result.stdout.splitlines()


def test_folders_are_compared_by_where_they_really_are(tmp_path: Path) -> None:
    data, out = tmp_path / "state", tmp_path / "backup"
    (data / "service-keys").mkdir(parents=True)
    (data / "a.txt").write_text("a", encoding="utf-8")
    (tmp_path / "files").symlink_to(data)
    _settings(tmp_path, f"AUTOBOT_DATA_DIR={data}", f"AUTOBOT_STORAGE_DIR={tmp_path / 'files'}")

    result = _run(tmp_path, "backup_backend_data", out)

    assert result.returncode == 0, result.stdout + result.stderr
    assert set(os.listdir(out)) == {"backend", "backend-code-data"}
    assert os.listdir(out / "backend") == ["a.txt"]


@pytest.mark.parametrize("where", ["service-keys", "service-keys/inner", "cores"])
def test_a_data_folder_that_is_never_copied_is_refused(tmp_path: Path, where: str) -> None:
    data = tmp_path / "install" / "autobot-backend" / "data" / where
    data.mkdir(parents=True)
    (data / "a.txt").write_text("a", encoding="utf-8")
    _settings(tmp_path, f"AUTOBOT_DATA_DIR={data}")

    result = _run(tmp_path, "backup_backend_data", tmp_path / "backup")

    assert result.returncode == 1, result.stdout + result.stderr
    assert "AUTOBOT_DATA_DIR is" in result.stdout and not (tmp_path / "backup").exists()


def test_a_setting_that_names_a_place_left_out_fails_the_backup(tmp_path: Path) -> None:
    data = tmp_path / "state"
    (data / "media-work" / "recordings").mkdir(parents=True)
    _settings(tmp_path, f"AUTOBOT_DATA_DIR={data}", f"AUTOBOT_UPLOAD_DIR={data / 'media-work' / 'recordings'}")

    result = _run(tmp_path, "backup_backend_data", tmp_path / "backup")

    assert result.returncode == 1, result.stdout + result.stderr
    assert "AUTOBOT_UPLOAD_DIR is" in result.stdout and "not copied with the data" in result.stdout


@pytest.mark.parametrize(
    ("keys", "setting", "status"),
    [
        ("state/vault", "", 0),
        ("disk/keys", "AUTOBOT_UPLOAD_DIR=disk/keys", 1),
        ("disk/keys", "AUTOBOT_UPLOAD_DIR=disk", 0),
    ],
    ids=["in the data folder", "named by a setting", "in a folder a setting names"],
)
def test_what_is_left_out_by_a_link_is_left_out_where_it_really_is(
    tmp_path: Path, keys: str, setting: str, status: int
) -> None:
    data, out = tmp_path / "state", tmp_path / "backup"
    for folder in (data, tmp_path / keys):
        folder.mkdir(parents=True)
        (folder / "kept.txt").write_text("a", encoding="utf-8")
    (tmp_path / keys / "a.pem").write_text("not a real one", encoding="utf-8")
    (data / "service-keys").symlink_to(tmp_path / keys)
    name, _, place = setting.partition("=")
    _settings(tmp_path, f"AUTOBOT_DATA_DIR={data}", *([f"{name}={tmp_path / place}"] if name else []))

    result = _run(tmp_path, "backup_backend_data", out)

    assert result.returncode == status, result.stdout + result.stderr
    assert (out / "backend" / "kept.txt").is_file()
    for copy in ("backend/vault", "backend-transcriber-uploads", "backend-transcriber-uploads/keys"):
        assert not (out / copy / "a.pem").exists()
    assert ("not copied with the data" in result.stdout) is bool(status)


@pytest.mark.parametrize("aiml", ["same", "other"])
def test_the_models_are_left_to_their_own_step_only_on_one_machine(tmp_path: Path, aiml: str) -> None:
    data, out = tmp_path / "state", tmp_path / "backup"
    (data / "models").mkdir(parents=True)
    (data / "models" / "weights.bin").write_bytes(b"0")
    _settings(tmp_path, f"AUTOBOT_DATA_DIR={data}")

    result = _run(tmp_path, "backup_backend_data", out, aiml=aiml, prelude=f"_BACKEND_DATA_DIR={data}")

    assert result.returncode == 0, result.stdout + result.stderr
    assert (out / "backend" / "models").exists() is (aiml == "other")
    assert ("models is not copied with the data" in result.stdout) is (aiml == "same")


def test_a_data_folder_that_is_not_there_fails_the_backup(tmp_path: Path) -> None:
    _settings(tmp_path, f"AUTOBOT_DATA_DIR={tmp_path / 'absent'}")

    result = _run(tmp_path, "backup_backend_data", tmp_path / "backup")

    assert result.returncode == 1, result.stdout + result.stderr
    assert "was not found" in result.stdout and "backup completed" not in result.stdout


@pytest.mark.parametrize("name", ["chromadb", "conversation_files"])
def test_a_link_out_of_the_data_folder_fails_the_backup_and_one_inside_does_not(tmp_path: Path, name: str) -> None:
    """Only the link itself is copied, so a store moved to another disk would be missing without a word."""
    data, out = tmp_path / "state", tmp_path / "backup"
    (data / "themes").mkdir(parents=True)
    (tmp_path / "disk").mkdir()
    (data / "current").symlink_to(data / "themes")
    _settings(tmp_path, f"AUTOBOT_DATA_DIR={data}")
    assert _run(tmp_path, "backup_backend_data", out).returncode == 0

    (data / name).symlink_to(tmp_path / "disk")
    result = _run(tmp_path, "backup_backend_data", out)

    assert result.returncode == 1, result.stdout + result.stderr
    assert f"{name} is a link to another place" in result.stdout


def test_an_unexpected_line_from_the_backend_fails_the_backup(tmp_path: Path) -> None:
    data, out = tmp_path / "state", tmp_path / "backup"
    data.mkdir()
    _settings(tmp_path, f"AUTOBOT_DATA_DIR={data}")

    result = _run(tmp_path, "backup_backend_data", out, prelude="_remote_special_files() { echo Welcome to the node; }")

    assert result.returncode == 1, result.stdout + result.stderr
    assert "Unexpected answer" in result.stdout


def test_a_database_whose_name_looks_like_an_address_is_copied(tmp_path: Path) -> None:
    data, out = tmp_path / "state", tmp_path / "backup"
    _database(data / "a %20?b#c.db", "row")
    _settings(tmp_path, f"AUTOBOT_DATA_DIR={data}")

    result = _run(tmp_path, "backup_backend_data", out)

    assert result.returncode == 0, result.stdout + result.stderr
    assert _rows(out / "backend" / "a %20?b#c.db") == [("row",)]


def test_a_database_whose_name_looks_like_a_pattern_leaves_the_other_files_alone(tmp_path: Path) -> None:
    data, out = tmp_path / "state", tmp_path / "backup"
    _database(data / "a[1].db", "row")
    (data / "a1.db").write_text("a plain file", encoding="utf-8")
    (data / "a[1].db-wal").write_bytes(b"")
    _settings(tmp_path, f"AUTOBOT_DATA_DIR={data}")

    result = _run(tmp_path, "backup_backend_data", out)

    assert result.returncode == 0, result.stdout + result.stderr
    assert _rows(out / "backend" / "a[1].db") == [("row",)]
    assert (out / "backend" / "a1.db").is_file() and not (out / "backend" / "a[1].db-wal").exists()


def test_settings_that_cannot_be_read_fail_the_backup_and_the_default_folder_is_still_copied(tmp_path: Path) -> None:
    data, out = tmp_path / "default", tmp_path / "backup"
    data.mkdir()
    (data / "a.txt").write_text("a", encoding="utf-8")

    result = _run(tmp_path, "backup_backend_data", out, prelude=f"_BACKEND_DATA_DIR={data}")

    assert result.returncode == 1, result.stdout + result.stderr
    assert (out / "backend" / "a.txt").is_file()


@pytest.mark.parametrize(
    "snapshot", [":", "printf '100\\nabc'", "printf '40\\nnot a database, and longer than a header'"]
)
def test_a_damaged_copy_of_a_database_fails_the_backup(tmp_path: Path, snapshot: str) -> None:
    data, out = tmp_path / "state", tmp_path / "backup"
    _database(data / "conversation_files.db", "row")
    (data / "a.txt").write_text("a", encoding="utf-8")
    _settings(tmp_path, f"AUTOBOT_DATA_DIR={data}")

    result = _run(tmp_path, "backup_backend_data", out, prelude=f"_remote_sqlite_snapshot() {{ {snapshot}; }}")

    assert result.returncode == 1, result.stdout + result.stderr
    assert not (out / "backend" / "conversation_files.db").exists()
    assert (out / "backend" / "a.txt").is_file(), "the rest is copied all the same"


def test_the_cleanup_deletes_old_backups_and_nothing_inside_a_new_one(tmp_path: Path) -> None:
    """A copy keeps the dates of its files, so an old folder of a user in it looks like an old backup."""
    script = (_UTILS / "backup.sh").read_text(encoding="utf-8")
    cleanup = re.search(r"^cleanup_backups\(\) \{.*?^\}", script, re.MULTILINE | re.DOTALL)
    assert cleanup is not None
    kept = tmp_path / "full-20260101-000000" / "backend" / "workspaces"
    old_folder, old_archive = tmp_path / "full-20250101-000000", tmp_path / "full-20250102-000000.tar.gz"
    for path in (kept / "project-2024", old_folder):
        path.mkdir(parents=True)
    for path in (kept / "export.tar.gz", old_archive):
        path.write_bytes(b"")
    for path in (kept / "project-2024", kept / "export.tar.gz", old_folder, old_archive):
        os.utime(path, (0, 0))

    program = f'log() {{ :; }}\nBACKUP_BASE_DIR="$1"\n{cleanup.group()}\ncleanup_backups 30\n'
    subprocess.run(["bash", "-c", program, "cleanup", str(tmp_path)], check=True, timeout=60)

    assert (kept / "project-2024").is_dir() and (kept / "export.tar.gz").is_file()
    assert not old_folder.exists() and not old_archive.exists()


def test_the_backup_script_uses_it_and_counts_its_failure() -> None:
    script = (_UTILS / "backup.sh").read_text(encoding="utf-8")

    assert 'source "$SCRIPT_DIR/backup-backend-data.sh"' in script
    assert 'backup_backend_data "$data_backup_dir" || failed=1' in script
    assert "/var/lib/autobot/data" not in script, "the folder the role never creates"
    assert script.index('"$argument" != "--compress"') < script.index("while [[ $# -gt 0 ]]"), "read before --full runs"
    assert "((success++))" not in script, "0 counts as an error under set -e and ends the script at the first failure"
