# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Agent packages: kept where only the manager writes, complete when they have their name, and few (#15334)."""

from __future__ import annotations

import importlib.util
import os
import stat
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

_SOURCE = Path(__file__).resolve().parents[2] / "services" / "code_distributor.py"


@pytest.fixture
def module(tmp_path, monkeypatch):
    """The real module; what it takes from the application is a stand-in while it loads."""
    stand_ins = {
        "config": SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path / "data")),
        "models.database": SimpleNamespace(Setting=MagicMock()),
        "services.database": SimpleNamespace(db_service=MagicMock()),
        "services.git_tracker": SimpleNamespace(DEFAULT_REPO_PATH=str(tmp_path / "checkout")),
    }
    for name, stand_in in stand_ins.items():
        monkeypatch.setitem(sys.modules, name, stand_in)
    spec = importlib.util.spec_from_file_location("_code_distributor_15334", _SOURCE)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    agent = tmp_path / "checkout" / loaded.AGENT_CODE_PATH
    agent.mkdir(parents=True)
    (agent / "agent.py").write_text("pass\n", encoding="utf-8")
    return loaded


@pytest.mark.asyncio
async def test_a_package_is_complete_and_in_a_folder_only_the_manager_enters(module, tmp_path) -> None:
    folder = tmp_path / "data" / module.CODE_PACKAGE_DIR_NAME
    folder.mkdir(parents=True, mode=0o777)
    package = await module.CodeDistributor(module.DEFAULT_REPO_PATH).build_package("a" * 40)
    assert package.parent == folder and stat.S_IMODE(folder.stat().st_mode) == 0o700
    with tarfile.open(package) as tar:
        assert {"agent/agent.py", "version.json"} <= set(tar.getnames())


def _last_used(package: Path, seconds_ago: int) -> None:
    then = package.stat().st_mtime - seconds_ago
    os.utime(package, (then, then))


@pytest.mark.asyncio
async def test_a_package_just_handed_out_stays_for_its_download(module, monkeypatch) -> None:
    """Its request has the path, but may not have opened the file when another request builds the next package."""
    monkeypatch.setattr(module, "CODE_PACKAGES_KEPT", 1)
    distributor = module.CodeDistributor(module.DEFAULT_REPO_PATH)
    package = await distributor.build_package("a" * 40)
    _last_used(package, 2 * module.CODE_PACKAGE_MIN_AGE)
    assert await distributor.build_package("a" * 40) == package  # an old one, handed out again
    await distributor.build_package("b" * 40)
    assert package.exists()
    _last_used(package, 2 * module.CODE_PACKAGE_MIN_AGE)
    await distributor.build_package("c" * 40)
    assert not package.exists()


@pytest.mark.asyncio
async def test_only_the_newest_packages_stay(module, monkeypatch) -> None:
    monkeypatch.setattr(module, "CODE_PACKAGES_KEPT", 2)
    distributor = module.CodeDistributor(module.DEFAULT_REPO_PATH)
    for age, commit in ((3, "a" * 40), (2, "b" * 40), (1, "c" * 40)):
        _last_used(await distributor.build_package(commit), age * module.CODE_PACKAGE_MIN_AGE + 60)
    (distributor.package_dir / "notes.txt").touch()
    await distributor.build_package("d" * 40)
    names = sorted(path.name for path in distributor.package_dir.iterdir())
    assert names == ["notes.txt", f"slm-agent-{'c' * 12}.tar.gz", f"slm-agent-{'d' * 12}.tar.gz"]


@pytest.mark.asyncio
async def test_an_interrupted_build_is_never_served(module, monkeypatch) -> None:
    distributor = module.CodeDistributor(module.DEFAULT_REPO_PATH)
    with monkeypatch.context() as broken:
        broken.setattr(module, "utc_timestamp", MagicMock(side_effect=OSError("disk full")))
        assert await distributor.build_package("a" * 40) is None
    assert not list(distributor.package_dir.glob("*.tar.gz"))
    assert await distributor.build_package("b" * 40)
    assert not list(distributor.package_dir.glob("*.part")), "what the interrupted build left is removed"
