# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#18336: one resolver for the local ChromaDB folder, seen through its callers. No store is moved."""

from pathlib import Path
from types import SimpleNamespace

import pytest

import utils.chromadb_client as sync_mod
from autobot_shared import runtime_data_paths
from knowledge import chroma_settings
from utils import paths_manager


@pytest.fixture
def folders(tmp_path, monkeypatch):
    """A project root and a start directory that differ, with the local store in use."""
    start = tmp_path / "start"
    start.mkdir()
    monkeypatch.chdir(start)
    monkeypatch.setattr(runtime_data_paths, "project_root", lambda: tmp_path)
    monkeypatch.setattr(runtime_data_paths, "REDIRECT", None)
    monkeypatch.setattr(sync_mod, "_CHROMADB_HOST", "")
    monkeypatch.setattr(sync_mod, "_sync_client_cache", {})
    logged = []
    monkeypatch.setattr("autobot_shared.logging_once.log_once", lambda *args: logged.append(args))
    return SimpleNamespace(root=tmp_path, start=start, home=tmp_path / "data" / "chromadb", logged=logged)


def _store(folder: Path) -> None:
    folder.mkdir(parents=True)
    (folder / "chroma.sqlite3").touch()


def _opened(monkeypatch, db_path: str) -> Path:
    """The folder ``get_chromadb_client(db_path)`` opens."""
    seen = []
    monkeypatch.setattr(sync_mod, "_open_local_client", lambda _key, path, *_a: seen.append(path))
    sync_mod.get_chromadb_client(db_path)
    return seen[0]


@pytest.mark.parametrize("db_path", ["", "data/chromadb", "./data/chromadb"])
def test_the_default_opens_the_project_store(folders, monkeypatch, db_path):
    assert _opened(monkeypatch, db_path) == folders.home
    assert folders.logged == []


def test_a_start_directory_store_stays_where_it_is_and_is_logged(folders, monkeypatch):
    _store(folders.start / "data" / "chromadb")
    _store(folders.home)
    assert _opened(monkeypatch, "data/chromadb").resolve() == folders.start / "data" / "chromadb"
    assert len({call[2] for call in folders.logged}) == 1  # one key, which log_once writes once


def test_a_configured_folder_is_opened_as_written(folders, monkeypatch):
    _store(folders.start / "data" / "chromadb")
    assert _opened(monkeypatch, "elsewhere/store") == Path("elsewhere/store")


@pytest.mark.parametrize("configured, expected", [("/home/user/kb", "/home/user/kb"), ("data/chromadb", None)])
def test_paths_manager_answers_as_the_opener_does(folders, monkeypatch, configured, expected):
    memory = {"chromadb": {"path": configured}}
    monkeypatch.setattr(paths_manager, "config_manager", SimpleNamespace(get=lambda *_a: memory))
    assert paths_manager.PathsManager.get_chromadb_path() == Path(expected or folders.home)


def test_the_knowledge_base_checks_look_in_the_folder_that_is_opened(folders):
    _store(folders.home)
    assert chroma_settings.holds_store(chroma_settings.DEFAULT_PATH)
    assert chroma_settings.is_default_store(str(folders.home))
    assert not chroma_settings.is_default_store(str(folders.root / "other"))


def test_migration_scripts_keep_their_old_folder_only_while_it_holds_a_store(folders):
    assert runtime_data_paths.chromadb_migration_store_dir() == folders.home
    old = folders.root / "autobot-infrastructure" / "shared" / "data" / "chromadb"
    _store(old)
    assert runtime_data_paths.chromadb_migration_store_dir() == old
