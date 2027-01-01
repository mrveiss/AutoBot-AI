# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#15287: a promoted skill is committed in the repository that holds it, and nothing else with it."""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

from autobot_shared.isolated_git import isolated_git_env
from skills.promoter import SkillPromoter


def _skill_target_git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True, env=isolated_git_env()
    ).stdout.strip()


def _repo_with_staged_file(repo: Path) -> Path:
    """A one-commit repository with an unrelated file staged and not committed."""
    (repo / "no-hooks").mkdir(parents=True)
    _skill_target_git(repo, "init", "-q")
    settings = {"user.email": "a@b.c", "user.name": "t", "commit.gpgsign": "false"}
    settings["core.hooksPath"] = str(repo / "no-hooks")  # a host-global hooks path must not run here
    for key, value in settings.items():
        _skill_target_git(repo, "config", key, value)
    _skill_target_git(repo, "commit", "-qm", "one", "--allow-empty")
    (repo / "unrelated.txt").write_text("staged\n", encoding="utf-8")
    _skill_target_git(repo, "add", "unrelated.txt")
    return repo


def test_the_commit_lands_in_the_skills_repository_with_the_skill_alone(tmp_path, monkeypatch) -> None:
    target = _repo_with_staged_file(tmp_path / "target")
    elsewhere = _repo_with_staged_file(tmp_path / "elsewhere")
    monkeypatch.chdir(elsewhere)  # where the process happens to run
    promoter = SkillPromoter(skills_base_dir=str(target / "skills"))

    asyncio.run(promoter.promote(name="demo", skill_md="# demo\n", skill_py=None))

    assert _skill_target_git(target, "show", "--name-only", "--format=", "HEAD") == "skills/demo/SKILL.md"
    assert _skill_target_git(target, "diff", "--cached", "--name-only") == "unrelated.txt"
    assert _skill_target_git(elsewhere, "log", "--format=%s") == "one"
    assert _skill_target_git(elsewhere, "diff", "--cached", "--name-only") == "unrelated.txt"
