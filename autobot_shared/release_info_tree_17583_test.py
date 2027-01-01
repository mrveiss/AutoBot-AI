# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A report says which tree it read, without saying where that tree is (#17583)."""

from __future__ import annotations

from pathlib import Path

import pytest

from autobot_shared import release_info
from autobot_shared.release_info import DEPLOYED_COMMIT_MARKER, describe_analyzed_tree
from autobot_shared.ssot_config import config

_SHA = "ab12" * 10


def _configure_code_source(monkeypatch, path: Path | None) -> None:
    """Path settings built from the real ``AUTOBOT_CODE_SOURCE`` variable, set to *path* or unset; no env file."""
    if path is None:
        monkeypatch.delenv("AUTOBOT_CODE_SOURCE", raising=False)
    else:
        monkeypatch.setenv("AUTOBOT_CODE_SOURCE", str(path))
    monkeypatch.setattr(config, "path", type(config.path)(_env_file=None))


def _tree(root: Path, *dirs: str) -> Path:
    for name in dirs:
        (root / name).mkdir(parents=True)
    (root / DEPLOYED_COMMIT_MARKER).write_text(_SHA, encoding="utf-8")
    return root


@pytest.mark.parametrize("sub", ["", "autobot-backend"])
def test_the_configured_code_source_is_named_as_the_deployed_copy(tmp_path, monkeypatch, sub):
    deployed = _tree(tmp_path / "code_source", ".git", "autobot-backend")
    _configure_code_source(monkeypatch, deployed)
    assert describe_analyzed_tree(deployed / sub) == {"kind": "code_source", "commit": _SHA[:12]}


@pytest.mark.parametrize("sub", ["", "autobot-backend"])
def test_a_checkout_is_a_repository_when_no_code_source_is_configured(tmp_path, monkeypatch, sub):
    checkout = _tree(tmp_path / "checkout", ".git", "autobot-backend", "autobot_shared")
    _configure_code_source(monkeypatch, None)
    assert describe_analyzed_tree(checkout / sub) == {"kind": "repository", "commit": _SHA[:12]}


def test_an_install_root_is_not_passed_off_as_the_repository(tmp_path, monkeypatch):
    install = _tree(tmp_path / "install", "autobot_shared", "autobot-backend", "code_source")
    _configure_code_source(monkeypatch, install / "code_source")
    assert describe_analyzed_tree(install) == {"kind": "install", "commit": _SHA[:12]}


def test_a_plain_directory_has_no_commit(tmp_path, monkeypatch):
    _configure_code_source(monkeypatch, None)
    assert describe_analyzed_tree(tmp_path) == {"kind": "directory", "commit": None}


def test_a_worktree_has_a_git_file_and_is_a_repository(tmp_path, monkeypatch):
    worktree = _tree(tmp_path / "worktree", "autobot-backend")
    (worktree / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
    _configure_code_source(monkeypatch, None)
    assert describe_analyzed_tree(worktree / "autobot-backend") == {"kind": "repository", "commit": _SHA[:12]}


def test_a_checkout_inside_code_source_is_not_the_deployed_copy(tmp_path, monkeypatch):
    deployed = _tree(tmp_path / "code_source", ".git")
    nested = _tree(deployed / "nested", ".git", "pkg")
    _configure_code_source(monkeypatch, deployed)
    assert describe_analyzed_tree(nested / "pkg")["kind"] == "repository"


def test_an_install_root_without_a_marker_has_no_commit(tmp_path, monkeypatch):
    install = tmp_path / "install"
    for name in ("autobot_shared", "autobot-backend"):
        (install / name).mkdir(parents=True)
    _configure_code_source(monkeypatch, None)
    assert describe_analyzed_tree(install) == {"kind": "install", "commit": None}


def test_a_deployed_copy_inside_a_checkout_names_its_own_commit(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    (checkout / ".git").mkdir(parents=True)
    deployed = _tree(checkout / "code_source", "autobot-backend")
    monkeypatch.setattr(release_info, "_git_output", lambda root, *args: "cd34" * 10)  # git finds the outer checkout
    _configure_code_source(monkeypatch, deployed)
    assert describe_analyzed_tree(deployed) == {"kind": "code_source", "commit": _SHA[:12]}
