# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#23454: the backend and the Celery pipeline open ONE transcriber database file.

They used to open two: the backend ``<TRANSCRIBER_DATA_DIR>/transcriber.db`` and Celery a cwd-relative
``data/transcriber.db``, so every upload's pipeline task failed with ``Recording N not found``. Both now
take the path from ``upload_security.transcriber_db_path``, resolved against the SSOT ``base_dir``.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from autobot_shared.ssot_config import config
from initialization import lifespan
from transcriber import database, upload_security


class _Recorder:
    """Stands in for ``Database``: records the path each process would open, opens nothing."""

    opened: list[str] = []

    def __init__(self, path: str) -> None:
        self.path = path
        _Recorder.opened.append(path)

    async def connect(self) -> None:
        return None


@pytest.fixture
def base(tmp_path: Path, monkeypatch) -> Path:
    """An SSOT base_dir, a different working directory, no overrides, and both openers recorded."""
    root = tmp_path / "install"
    monkeypatch.setattr(config.path, "base_dir", str(root))
    monkeypatch.setattr(config.path, "data_dir", "data")  # the default store is <data_dir>/transcriber (#23511)
    monkeypatch.chdir(tmp_path)  # the old cwd-relative default would land here, outside base_dir
    for name in ("TRANSCRIBER_DATA_DIR", "AUTOBOT_TRANSCRIBER_DB_PATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TRANSCRIBER_ENABLED", "true")
    monkeypatch.setattr(upload_security, "_configured_upload_dir", lambda: "")
    monkeypatch.setattr(database, "Database", _Recorder)
    monkeypatch.setattr(database, "_db_instance", None)
    monkeypatch.setattr(database, "_db_lock", asyncio.Lock())
    stub = SimpleNamespace(initialize_providers=lambda: None)
    monkeypatch.setitem(sys.modules, "voice_processing.providers.registry_init", stub)
    _Recorder.opened = []
    return root


async def _both_sides() -> tuple[str, str]:
    """The file the backend's startup opens, then the one the Celery pipeline's accessor opens."""
    await lifespan._init_transcriber_db(SimpleNamespace(state=SimpleNamespace()))
    await database.get_transcriber_db()
    assert len(_Recorder.opened) == 2, _Recorder.opened
    return _Recorder.opened[0], _Recorder.opened[1]


@pytest.mark.asyncio
async def test_with_nothing_set_the_backend_and_celery_open_the_same_file(base: Path) -> None:
    backend, celery = await _both_sides()
    assert backend == celery == str((base / "data" / "transcriber" / "transcriber.db").resolve())


@pytest.mark.asyncio
async def test_contrast_the_file_does_not_follow_the_working_directory(base: Path, tmp_path: Path, monkeypatch) -> None:
    """The old defaults were cwd-relative, so a second working directory opened a second file; now it cannot."""
    first = await _both_sides()
    elsewhere = tmp_path / "other-cwd"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.setattr(database, "_db_instance", None)
    _Recorder.opened = []
    assert await _both_sides() == first


@pytest.mark.asyncio
async def test_one_override_moves_both_sides(base: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_DB_PATH", str(tmp_path / "elsewhere" / "t.db"))
    backend, celery = await _both_sides()
    assert backend == celery == str((tmp_path / "elsewhere" / "t.db").resolve())


def test_a_relative_data_dir_is_resolved_against_base_dir_not_the_cwd(base: Path, monkeypatch) -> None:
    monkeypatch.setenv("TRANSCRIBER_DATA_DIR", "store")
    assert upload_security.transcriber_db_path() == (base / "store" / "transcriber.db").resolve()


@pytest.mark.asyncio
async def test_celery_creates_the_directory_when_it_starts_before_the_backend(base: Path) -> None:
    await database.get_transcriber_db()
    assert (base / "data" / "transcriber").is_dir()


def test_a_relative_upload_dir_is_resolved_against_base_dir_not_the_cwd(base: Path, monkeypatch) -> None:
    monkeypatch.setattr(upload_security, "_configured_upload_dir", lambda: " uploads-x ")
    assert upload_security.get_upload_base_dir() == (base / "uploads-x").resolve()


@pytest.mark.asyncio
async def test_the_backend_creates_an_overrides_missing_directory_at_startup(base: Path, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("AUTOBOT_TRANSCRIBER_DB_PATH", str(tmp_path / "not-yet" / "t.db"))
    await lifespan._init_transcriber_db(SimpleNamespace(state=SimpleNamespace()))
    assert (tmp_path / "not-yet").is_dir()
