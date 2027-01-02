# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A file in a watched folder reaches the Knowledge Base, cleaned, and only from inside the folder (#24407)."""

from pathlib import Path

import pytest

import security.protected_paths as protected_paths
import services.kb_folder_watcher as watcher_module
import services.kb_watch_ingest as ingest_module
from services.kb_folder_watcher import KBFolderWatcherService, WatchFolderConfig

KEY = "AKIA" + "A" * 16


@pytest.fixture
def stored(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    texts: list[str] = []

    async def _ingest(folder_id, config, file_path, content, pages=None):
        texts.append(content)
        return {"status": "success"}

    monkeypatch.setattr(watcher_module, "ingest_watched_file", _ingest)
    return texts


def _file(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _linked_out(tmp_path: Path) -> Path:
    """A watched folder holding a link to a file outside it."""
    outside = _file(tmp_path / "outside.txt", "not for the knowledge base")
    watched = tmp_path / "watched"
    watched.mkdir()
    (watched / "link.txt").symlink_to(outside)
    return watched


def _service(folder: Path) -> KBFolderWatcherService:
    service = KBFolderWatcherService()
    service._configs["f1"] = WatchFolderConfig(folder_id="f1", path=str(folder), collection="docs")
    service._stats["f1"] = {"files_ingested": 0, "last_change": None, "errors": 0, "last_error": None}
    return service


@pytest.mark.asyncio
async def test_a_new_file_is_stored_with_its_credential_masked(tmp_path: Path, stored: list[str]) -> None:
    _file(tmp_path / "notes.txt", f"The weekly report. Key {KEY} is in here.")
    service = _service(tmp_path)

    await service._process_single_change("f1", tmp_path / "notes.txt", "created")

    assert service._stats["f1"]["files_ingested"] == 1
    assert "weekly report" in stored[0]
    assert KEY not in stored[0]


@pytest.mark.asyncio
async def test_a_link_out_of_the_watched_folder_is_refused(tmp_path: Path, stored: list[str]) -> None:
    watched = _linked_out(tmp_path)
    service = _service(watched)

    await service._process_single_change("f1", watched / "link.txt", "created")

    assert stored == []
    assert "ContainmentError" in service._stats["f1"]["last_error"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "watched", ["data", "data/inner", "."], ids=["the-folder-itself", "inside-it", "a-folder-that-contains-it"]
)
async def test_nothing_is_stored_from_the_data_directory(
    tmp_path: Path, stored: list[str], monkeypatch: pytest.MonkeyPatch, watched: str
) -> None:
    data = tmp_path / "data"
    secret = _file(data / "inner" / "notes.txt", "the program's own data")
    monkeypatch.setattr(
        ingest_module,
        "is_protected_path",
        lambda path: protected_paths.is_protected_path(path, excluded_roots=[data.resolve()]),
    )
    service = _service(tmp_path / watched)

    await service._process_single_change("f1", secret, "created")

    assert stored == []
    assert "protected place" in service._stats["f1"]["last_error"]


@pytest.mark.asyncio
async def test_an_environment_file_is_never_stored(tmp_path: Path, stored: list[str]) -> None:
    _file(tmp_path / ".env.local.txt", "SETTING=1")
    service = _service(tmp_path)

    await service._process_single_change("f1", tmp_path / ".env.local.txt", "created")

    assert stored == []
    assert "protected place" in service._stats["f1"]["last_error"]
