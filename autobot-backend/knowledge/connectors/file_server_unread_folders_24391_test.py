# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24391: a run of the file server connector says which folders it could not read."""

from __future__ import annotations

import errno
import os
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fakeredis.aioredis import FakeRedis

from knowledge.connectors.file_server import FileServerConnector
from knowledge.connectors.models import ConnectorConfig


@pytest.fixture
def kb(monkeypatch) -> AsyncMock:
    made = AsyncMock(store_fact=AsyncMock(return_value={"status": "success"}))
    monkeypatch.setattr("autobot_shared.redis_client.get_async_redis_client", AsyncMock(return_value=FakeRedis()))
    monkeypatch.setattr("knowledge.get_knowledge_base", AsyncMock(return_value=made))
    return made


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    for rel in ("open.md", "closed/first.md", "closed/below/deep.md"):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"text of {rel}", encoding="utf-8")
    return tmp_path


@pytest.fixture()
def tree_with_two_closed_files(tree: Path) -> Path:
    (tree / "closed" / "second.md").write_text("text", encoding="utf-8")
    return tree


def _fails_to_list(monkeypatch, folder: Path, number: int) -> None:
    """Listing *folder* fails as it does on a mounted share; rights set on a real one do not bind root, as CI may be."""
    listed = os.scandir

    def _scandir(path="."):
        if Path(path) == folder:
            raise OSError(number, os.strerror(number), str(path))  # the constructor picks PermissionError and the like
        return listed(path)

    monkeypatch.setattr(os, "scandir", _scandir)


def _fails_to_look_up(monkeypatch, name: str, number: int) -> None:
    looked_up = Path.stat

    def _stat(path, **kwargs):
        if path.name == name:
            raise OSError(number, os.strerror(number), str(path))
        return looked_up(path, **kwargs)

    monkeypatch.setattr(Path, "stat", _stat)


def _connector(base: Path, **config) -> FileServerConnector:
    config = {"base_path": str(base), **config}
    return FileServerConnector(ConnectorConfig(connector_id="c1", connector_type="t", name="t", config=config))


async def test_a_closed_subfolder_is_named_and_the_run_is_a_success(kb, tree, monkeypatch) -> None:
    _fails_to_list(monkeypatch, tree / "closed", errno.EACCES)

    result = await _connector(tree).sync()

    assert (result.status, result.errors, result.added) == ("success", [], 1)
    (warning,) = result.warnings
    assert "the folder closed," in warning


async def test_files_that_were_stored_from_a_folder_stay_when_it_is_closed(kb, tree, monkeypatch) -> None:
    assert (await _connector(tree).sync()).added == 3
    _fails_to_list(monkeypatch, tree / "closed", errno.EACCES)
    kb.reset_mock()

    result = await _connector(tree).sync(incremental=False)

    assert (result.deleted, result.added, len(result.warnings)) == (0, 1, 1)
    assert [call[0] for call in kb.method_calls] == ["store_fact"], "nothing is asked of the store but to keep a text"


async def test_a_folder_that_may_be_listed_and_not_gone_into_is_named_once(
    kb, tree_with_two_closed_files, monkeypatch
) -> None:
    for name in ("first.md", "second.md"):
        _fails_to_look_up(monkeypatch, name, errno.EACCES)

    result = await _connector(tree_with_two_closed_files).sync()

    assert (result.status, result.added, len(result.warnings)) == ("success", 2, 1)
    assert "the folder closed," in result.warnings[0]


@pytest.mark.parametrize(
    "fails, where, number",
    [
        (_fails_to_list, "", errno.EACCES),
        (_fails_to_list, "closed", errno.EIO),
        (_fails_to_look_up, "open.md", errno.ESTALE),
    ],
    ids=["the-base-folder", "a-subfolder-of-a-share-that-does-not-answer", "a-file"],
)
async def test_what_may_be_over_at_the_next_run_is_a_gap(kb, tree, monkeypatch, fails, where, number) -> None:
    fails(monkeypatch, tree / where if fails is _fails_to_list else where, number)

    result = await _connector(tree).sync()

    assert (result.status, len(result.errors), result.warnings) == ("partial", 1, [])
    assert "not read to its end" in result.errors[0]


@pytest.mark.parametrize(
    "folder, config, number",
    [
        ("closed", {"exclude_patterns": ["closed/*"]}, errno.EACCES),
        ("node_modules", {}, errno.EACCES),
        ("closed", {}, errno.ENOENT),
    ],
    ids=["excluded-by-pattern", "skipped-by-default", "gone-meanwhile"],
)
async def test_contrast_a_folder_that_is_not_wanted_or_gone_is_not_named(
    kb, tree, monkeypatch, folder, config, number
) -> None:
    (tree / "node_modules").mkdir()
    _fails_to_list(monkeypatch, tree / folder, number)

    result = await _connector(tree, **config).sync()

    assert (result.status, result.warnings) == ("success", [])
