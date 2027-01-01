# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Skill Promoter (Phase 6)

Writes an approved draft skill to autobot-backend/skills/builtin/
and optionally commits it to git.
"""

import asyncio
import os
import re
from typing import List

from autobot_shared.git_probe import communicate_git, git_verb, start_git
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config

logger = get_logger(__name__)


class SkillPromoter:
    """Promotes a draft skill package to the builtin codebase directory."""

    def __init__(self, skills_base_dir: str | None = None) -> None:
        """Initialize with optional override for the builtin skills directory."""
        base = config.base_dir
        self.skills_dir = skills_base_dir or os.path.join(base, "autobot-backend", "skills", "builtin")

    async def promote(
        self,
        name: str,
        skill_md: str,
        skill_py: str | None,
        issue_ref: str = "",
        auto_commit: bool = True,
    ) -> str:
        """Write skill files to disk and optionally git commit.

        Returns the path to the promoted skill directory.
        """
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", name):
            raise ValueError(
                f"Invalid skill name '{name}': must be 1-64 chars, lowercase letters," " digits, and hyphens only"
            )
        dest = os.path.join(self.skills_dir, name)
        os.makedirs(dest, exist_ok=True)
        self._write_skill_md(dest, skill_md)
        if skill_py:
            self._write_skill_py(dest, skill_py)
        if auto_commit:
            await self._lint_and_commit(dest, name, issue_ref)
        logger.info("Skill promoted to disk: %s -> %s", name, dest)
        return dest

    @staticmethod
    def _write_skill_md(dest: str, skill_md: str) -> None:
        """Write SKILL.md content to the destination directory."""
        with open(os.path.join(dest, "SKILL.md"), "w", encoding="utf-8") as f:
            f.write(skill_md)

    @staticmethod
    def _write_skill_py(dest: str, skill_py: str) -> None:
        """Write skill.py content to the destination directory."""
        with open(os.path.join(dest, "skill.py"), "w", encoding="utf-8") as f:
            f.write(skill_py)

    async def _lint_and_commit(self, dest: str, name: str, issue_ref: str) -> None:
        """Run ruff --fix on skill.py then git commit the promoted skill."""
        skill_py_path = os.path.join(dest, "skill.py")
        if os.path.exists(skill_py_path):
            await _run_cmd(["ruff", "check", "--fix", skill_py_path])
        ref = f" (#{issue_ref})" if issue_ref else ""
        msg = f"feat(skills): promote {name} skill to builtin{ref}"
        # The repository is the one that holds the skill, not whatever folder the process runs in, and the
        # commit takes this skill's files only, not what else is staged there (#15287).
        await _run_git_must_succeed("-C", dest, "add", ".")
        await _run_git_must_succeed("-C", dest, "commit", "-m", msg, "--", ".")
        logger.info("Committed promoted skill: %s", name)


async def _run_git_must_succeed(*argv: str) -> None:
    """Run ``git <argv>`` through the canonical strict-env start (#16218); RuntimeError on failure."""
    proc = await start_git(*argv)
    try:
        _, stderr = await communicate_git(proc, git_verb(argv))
    except asyncio.TimeoutError as exc:
        raise RuntimeError(f"Command git {git_verb(argv)} timed out") from exc
    _check_exit(proc, "git", stderr, must_succeed=True)


async def _run_cmd(cmd: List[str], must_succeed: bool = False) -> None:
    """Run a subprocess command; log stderr on failure.

    Raises RuntimeError if must_succeed is True and command fails.
    """
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    await _finish_cmd(proc, cmd[0], must_succeed)


async def _finish_cmd(proc: "asyncio.subprocess.Process", name: str, must_succeed: bool) -> None:
    """Wait for *proc*; log (or raise when *must_succeed*) its stderr on a non-zero exit."""
    _, stderr = await proc.communicate()
    _check_exit(proc, name, stderr, must_succeed)


def _check_exit(proc: "asyncio.subprocess.Process", name: str, stderr: bytes, must_succeed: bool) -> None:
    """Log (or raise when *must_succeed*) *stderr* of a command that exited non-zero."""
    if proc.returncode != 0:
        msg = f"Command {name} failed: {stderr.decode('utf-8', errors='replace')}"
        if must_succeed:
            raise RuntimeError(msg)
        logger.warning(msg)
