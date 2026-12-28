# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""scripts/ci/mock_path_artifacts.sh turns red on a directory a mock created, and ci.yml runs it (#14895)."""

from __future__ import annotations

import os
import subprocess  # nosec B404  # fixed argv, no shell
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock, NonCallableMagicMock

import pytest
import yaml

from autobot_shared.paths import project_root

_SCRIPT = Path(__file__).with_name("mock_path_artifacts.sh")
_CI = project_root() / ".github" / "workflows" / "ci.yml"


def _run(tree: Path) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(_SCRIPT), str(tree)], capture_output=True, text=True, check=False)


def test_a_tree_without_mock_paths_passes(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "about_MagicMock.md").touch()
    done = _run(tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.mark.parametrize("kind", [MagicMock, AsyncMock, NonCallableMagicMock])
def test_the_directory_a_real_mock_creates_is_red(tmp_path, kind):
    """The path is the one the mock itself answers with, one level down, where the SLM tests run."""
    made = tmp_path / "autobot-slm-backend" / os.fspath(kind(name="settings").backup_dir)
    made.mkdir(parents=True)
    done = _run(tmp_path)
    assert done.returncode == 1
    assert "::error::a test created autobot-slm-backend/" in done.stdout
    assert "settings.backup_dir" in done.stdout


@pytest.mark.parametrize("kind", [Mock, MagicMock])
def test_a_mock_turned_into_text_is_red(tmp_path, kind):
    (tmp_path / str(kind(name="log_dir"))).mkdir()
    assert _run(tmp_path).returncode == 1


def test_a_tree_that_cannot_be_searched_is_not_a_pass(tmp_path):
    assert _run(tmp_path / "absent").returncode == 2


def test_the_python_shard_searches_the_tree_after_every_pytest_step():
    steps = yaml.safe_load(_CI.read_text(encoding="utf-8"))["jobs"]["python-shard"]["steps"]
    runs = [step.get("run", "") for step in steps]
    (position,) = [i for i, run in enumerate(runs) if _SCRIPT.name in run]
    assert position > max(i for i, run in enumerate(runs) if "-m pytest" in run)
    assert steps[position]["if"] == "${{ !cancelled() }}"
    assert "continue-on-error" not in steps[position]
