# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Git repository skill sync (Phase 3)."""

import asyncio
import os
import tempfile
from typing import Any, Dict, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.paths import hardened_clone_args, scrubbed_git_env
from skills.sync.base_sync import BaseRepoSync
from skills.sync.local_sync import LocalDirSync

logger = get_logger(__name__)


class GitRepoSync(BaseRepoSync):
    """Sync skills from a git repository.

    Clones the repo to a temp directory then delegates to LocalDirSync.
    """

    def __init__(self, url: str, branch: str = "main") -> None:
        """Initialize with repository URL and branch name."""
        self.url = url
        self.branch = branch

    async def discover(self) -> List[Dict[str, Any]]:
        """Clone/pull git repo then scan for skill directories."""
        with tempfile.TemporaryDirectory() as tmpdir:
            await self._clone(tmpdir)
            skills_dir = self._find_skills_dir(tmpdir)
            return await LocalDirSync(skills_dir).discover()

    def _clone_args(self, dest: str) -> list[str]:
        """Hardened ``git`` args (after ``git``) for the clone (#19080)."""
        return [*hardened_clone_args(), "--branch", self.branch, "--", self.url, dest]

    async def _clone(self, dest: str) -> None:
        """Clone repo shallowly into dest directory."""
        try:
            proc = await asyncio.create_subprocess_exec(
                "git",
                *self._clone_args(dest),
                stderr=asyncio.subprocess.PIPE,
                env=scrubbed_git_env(),
            )
        except FileNotFoundError as exc:
            raise RuntimeError("git clone failed: git binary not found on PATH") from exc
        _, stderr = await proc.communicate()
        if proc.returncode != 0:
            raise RuntimeError(f"git clone failed: {stderr.decode('utf-8', errors='replace')}")
        logger.info("Cloned skill repo %s@%s", self.url, self.branch)

    @staticmethod
    def _find_skills_dir(repo_root: str) -> str:
        """Return skills/ subdir if it exists, else repo root."""
        skills_sub = os.path.join(repo_root, "skills")
        return skills_sub if os.path.isdir(skills_sub) else repo_root
