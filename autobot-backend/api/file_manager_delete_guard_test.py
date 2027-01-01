# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Deleting a folder must not take unsaved work with it (#15777, #24526).

Every refusal test has a matching permission test: a guard that refuses everything would pass the first
half and be useless in production. What the two addresses answer is judged in ``file_manager_test.py``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi import HTTPException

from api import file_manager_delete_guard as guard
from autobot_shared.env_utils import env_int_clamped
from autobot_shared.isolated_git import git, make_repo


def _repo(path: Path) -> Path:
    make_repo(path)
    (path / "tracked.txt").write_text("committed\n", encoding="utf-8")
    git(path, "add", "-A")
    git(path, "commit", "-qm", "seed")
    return path


def _ask(root: Path, folder: Path, *, recursive: bool = True, force: bool = False) -> None:
    asyncio.run(
        guard.require_deletable(root, folder, "work", guard.entry_count(folder), recursive=recursive, force=force)
    )


def _refused(root: Path, folder: Path, **flags: bool) -> dict:
    with pytest.raises(HTTPException) as exc:
        _ask(root, folder, **flags)
    assert exc.value.status_code == 409
    return exc.value.detail


# ---------------------------------------------------------------------- content


def test_a_folder_with_content_needs_recursive(tmp_path):
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")

    detail = _refused(tmp_path, tmp_path, recursive=False)

    assert (detail["code"], detail["count"]) == (guard.FOLDER_NOT_EMPTY, 1)
    assert "recursive=true" in detail["message"]
    _ask(tmp_path, tmp_path, recursive=True)


def test_an_empty_folder_needs_nothing(tmp_path):
    _ask(tmp_path, tmp_path, recursive=False)


def test_an_empty_folder_in_a_repository_needs_nothing(tmp_path):
    repo = _repo(tmp_path / "repo")
    (repo / "empty").mkdir()

    _ask(tmp_path, repo / "empty", recursive=False)


@pytest.mark.parametrize("part", [".git", ".git/objects"])
def test_the_folder_git_itself_keeps_its_work_in_needs_force(tmp_path, part):
    repo = _repo(tmp_path / "repo")

    assert _refused(tmp_path, repo / part)["code"] == guard.UNCOMMITTED_WORK_UNKNOWN
    _ask(tmp_path, repo / part, force=True)


def test_a_folder_that_vanished_after_the_count_does_not_fail_the_guard(tmp_path):
    """The guard is given the count, so it never counts a folder that is gone."""
    folder = tmp_path / "gone"
    folder.mkdir()
    entries = guard.entry_count(folder)
    folder.rmdir()

    asyncio.run(guard.require_deletable(tmp_path, folder, "gone", entries, recursive=True, force=True))


# ---------------------------------------------------------------------- uncommitted work


def test_a_clean_work_tree_needs_only_recursive(tmp_path):
    repo = _repo(tmp_path / "repo")

    _ask(tmp_path, repo)


@pytest.mark.parametrize("change", ["untracked", "modified", "staged"])
def test_uncommitted_work_needs_force(tmp_path, change):
    repo = _repo(tmp_path / "repo")
    name = "tracked.txt" if change == "modified" else "unsaved.txt"
    (repo / name).write_text("hours of work\n", encoding="utf-8")
    if change == "staged":
        git(repo, "add", "-A")

    detail = _refused(tmp_path, repo)

    assert (detail["code"], detail["count"]) == (guard.UNCOMMITTED_WORK, 1)
    assert "force=true" in detail["message"]
    _ask(tmp_path, repo, force=True)


def test_only_work_inside_the_folder_counts(tmp_path):
    """A change elsewhere in the same repository is not lost, so it does not stop the delete."""
    repo = _repo(tmp_path / "repo")
    (repo / "docs").mkdir()
    (repo / "docs" / "saved.txt").write_text("saved\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "docs")
    (repo / "unsaved.txt").write_text("elsewhere\n", encoding="utf-8")

    _ask(tmp_path, repo / "docs")
    (repo / "docs" / "unsaved.txt").write_text("here\n", encoding="utf-8")
    assert _refused(tmp_path, repo / "docs")["code"] == guard.UNCOMMITTED_WORK


def test_work_in_a_repository_below_the_folder_counts(tmp_path):
    folder = tmp_path / "projects"
    repo = _repo(folder / "team" / "repo")

    _ask(tmp_path, folder)
    (repo / "unsaved.txt").write_text("x", encoding="utf-8")
    assert _refused(tmp_path, folder)["code"] == guard.UNCOMMITTED_WORK


@pytest.mark.parametrize("staged", [False, True], ids=["moved", "staged"])
def test_a_repository_recorded_inside_another_counts_when_its_head_moved(tmp_path, staged):
    """A submodule entry: the inner repository is clean, only the outer one still records the old commit."""
    repo = _repo(tmp_path / "repo")
    inner = _repo(repo / "lib")
    git(repo, "add", "lib")
    git(repo, "commit", "-qm", "record lib")
    _ask(tmp_path, repo)
    (inner / "tracked.txt").write_text("newer\n", encoding="utf-8")
    git(inner, "commit", "-qam", "newer")
    if staged:
        git(repo, "add", "lib")

    detail = _refused(tmp_path, repo)

    assert (detail["code"], detail["count"]) == (guard.UNCOMMITTED_WORK, 1)
    _ask(tmp_path, repo, force=True)


def test_the_repositorys_own_settings_do_not_change_the_answer(tmp_path):
    repo = _repo(tmp_path / "repo")
    git(repo, "config", "status.showUntrackedFiles", "no")
    (repo / "unsaved.txt").write_text("x", encoding="utf-8")

    assert _refused(tmp_path, repo)["code"] == guard.UNCOMMITTED_WORK


def test_an_inherited_git_dir_does_not_change_the_answer(tmp_path, monkeypatch):
    repo, elsewhere = _repo(tmp_path / "repo"), _repo(tmp_path / "elsewhere")
    (elsewhere / "noise.txt").write_text("dirty over there\n", encoding="utf-8")
    monkeypatch.setenv("GIT_DIR", str(elsewhere / ".git"))

    _ask(tmp_path, repo)


def test_a_folder_name_with_pattern_characters_is_read_as_a_name(tmp_path):
    repo = _repo(tmp_path / "repo")
    folder = repo / "d[1]"
    folder.mkdir()
    (folder / "unsaved.txt").write_text("x", encoding="utf-8")

    assert _refused(tmp_path, folder)["code"] == guard.UNCOMMITTED_WORK


# ---------------------------------------------------------------------- git cannot tell


def test_a_repository_git_cannot_read_needs_force(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)

    detail = _refused(tmp_path, repo)

    assert (detail["code"], detail["count"]) == (guard.UNCOMMITTED_WORK_UNKNOWN, None)
    _ask(tmp_path, repo, force=True)


def test_a_git_that_does_not_start_needs_force(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "repo")

    async def _no_git(*_argv, **_options):
        raise FileNotFoundError("git")

    monkeypatch.setattr(guard, "start_git", _no_git)

    assert _refused(tmp_path, repo)["code"] == guard.UNCOMMITTED_WORK_UNKNOWN


def test_a_git_that_does_not_answer_in_time_needs_force(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "repo")
    monkeypatch.setattr(guard, "_GIT_STATUS_TIMEOUT_SECONDS", 0)

    assert _refused(tmp_path, repo)["code"] == guard.UNCOMMITTED_WORK_UNKNOWN


def test_the_timeout_cannot_be_configured_below_one(monkeypatch):
    monkeypatch.setenv("AUTOBOT_SANDBOX_GIT_STATUS_TIMEOUT_SECONDS", "0")

    assert env_int_clamped("AUTOBOT_SANDBOX_GIT_STATUS_TIMEOUT_SECONDS", 10, min_v=1) == 1


# ---------------------------------------------------------------------- which repositories count


def test_a_checkout_that_holds_the_root_does_not_count(tmp_path):
    """On a developer machine the root often sits inside a clone; its changes are not the folder's."""
    checkout = _repo(tmp_path / "checkout")
    folder = checkout / "root" / "scratch"
    folder.mkdir(parents=True)
    (folder / "a.txt").write_text("x", encoding="utf-8")

    _ask(checkout / "root", folder)


def test_a_repository_at_the_root_itself_counts(tmp_path):
    root = _repo(tmp_path / "root")
    (root / "work").mkdir()
    (root / "work" / "unsaved.txt").write_text("x", encoding="utf-8")

    assert _refused(root, root / "work")["code"] == guard.UNCOMMITTED_WORK
