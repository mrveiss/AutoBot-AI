# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Code Distributor Service (Issue #741).

Builds the agent code package served by ``GET /code-sync/nodes/{id}/package``.

Pushing code to nodes is not done here: every node sync -- manual, fleet and scheduled -- runs the
fleet-sync job in ``api/code_sync.py`` (``update-all-nodes.yml``, which deploys autobot_shared
before the agent). The rsync path that lived here wrote to a directory #1163 retired (#19352).
"""

import asyncio
import hashlib
import io
import logging
import tarfile
import threading
import time
from pathlib import Path

from sqlalchemy import select

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.time_utils import utc_timestamp
from config import settings
from models.database import Setting
from services.database import db_service
from services.git_tracker import DEFAULT_REPO_PATH

logger = logging.getLogger(__name__)

CODE_PACKAGE_DIR_NAME = "code-packages"
#: How many finished packages stay, the newest first. More than one, so a node can still fetch the one before.
CODE_PACKAGES_KEPT = env_int_clamped("SLM_CODE_PACKAGES_KEPT", 3, 1, 100)
#: A package handed out more recently than this stays whatever the count, as a download may still read it (seconds).
CODE_PACKAGE_MIN_AGE = env_int_clamped("SLM_CODE_PACKAGE_MIN_AGE_SECONDS", 1800, 60, 86400)
AGENT_CODE_PATH = "autobot-slm-backend/slm/agent"  # Relative to the code_source checkout


class CodeDistributor:
    """
    Builds and distributes code packages to SLM agents.
    """

    def __init__(self, repo_path: str = DEFAULT_REPO_PATH):
        """
        Initialize CodeDistributor.

        Args:
            repo_path: Path to the git repository
        """
        self.repo_path = Path(repo_path)
        # In the manager's own data directory: a finished package is served as it is found, so no other local
        # account may be able to put one there (#15334).
        self.package_dir = settings.data_dir / CODE_PACKAGE_DIR_NAME
        self.package_dir.mkdir(parents=True, exist_ok=True)
        self.package_dir.chmod(0o700)
        self._writing = threading.Lock()

    async def get_current_commit(self) -> str | None:
        """Get current commit hash from database settings."""
        try:
            async with db_service.session() as db:
                result = await db.execute(select(Setting).where(Setting.key == "slm_agent_latest_commit"))
                setting = result.scalar_one_or_none()
                if setting:
                    return setting.value
        except Exception as e:
            logger.error("Failed to get commit hash from database: %s", e)
        return None

    async def build_package(self, commit_hash: str | None = None) -> Path | None:
        """
        Build a code package tarball for distribution.

        Args:
            commit_hash: Specific commit to package (default: current HEAD)

        Returns:
            Path to the created tarball or None if failed
        """
        if not commit_hash:
            commit_hash = await self.get_current_commit()

        if not commit_hash:
            logger.error("Cannot build package: no commit hash")
            return None

        agent_path = self.repo_path / AGENT_CODE_PATH
        if not agent_path.exists():
            logger.error("Agent code path not found: %s", agent_path)
            return None

        package_path = self.package_dir / f"slm-agent-{commit_hash[:12]}.tar.gz"
        try:
            # In a thread: reading and compressing the agent's files would hold up every other request.
            await asyncio.to_thread(self._write_package, agent_path, package_path, commit_hash)
        except Exception as e:
            logger.error("Failed to build package: %s", e)
            return None
        return package_path

    def _write_package(self, agent_path: Path, package_path: Path, commit_hash: str) -> None:
        """Write *package_path* unless it is there. It gets its name when complete, so no half package is served."""
        with self._writing:
            if package_path.exists():
                logger.debug("Package already exists: %s", package_path)
                package_path.touch()  # handed out again now: _drop_old_packages counts its age from here
                return
            partial = package_path.with_name(f"{package_path.name}.part")
            with tarfile.open(partial, "w:gz") as tar:
                tar.add(agent_path, arcname="agent")
                version = f'{{"commit": "{commit_hash}", "built_at": "{utc_timestamp()}"}}'.encode()
                version_info = tarfile.TarInfo(name="version.json")
                version_info.size = len(version)
                tar.addfile(version_info, io.BytesIO(version))
            partial.replace(package_path)
            logger.info("Built code package: %s", package_path)
            self._drop_old_packages()

    def _drop_old_packages(self) -> None:
        """Keep the ``CODE_PACKAGES_KEPT`` packages handed out last; the rest can be built again from the checkout.

        One handed out less than ``CODE_PACKAGE_MIN_AGE`` ago stays too: its download may not have opened it yet.
        A ``.part`` file is what an interrupted build left: only the build that calls this may write one.
        """
        used = {package: package.stat().st_mtime for package in self.package_dir.glob("slm-agent-*.tar.gz")}
        beyond = sorted(used, key=used.get, reverse=True)[CODE_PACKAGES_KEPT:]
        unused = [package for package in beyond if time.time() - used[package] > CODE_PACKAGE_MIN_AGE]
        for old in (*unused, *self.package_dir.glob("slm-agent-*.part")):
            try:
                old.unlink(missing_ok=True)
            except OSError as e:
                logger.warning("Old code package %s stays: %s", old.name, e)

    def get_package_checksum(self, package_path: Path) -> str:
        """Calculate SHA256 checksum of package."""
        sha256 = hashlib.sha256()
        with open(package_path, "rb") as f:
            for chunk in iter(lambda: f.read(8192), b""):
                sha256.update(chunk)
        return sha256.hexdigest()


# Singleton instance
_distributor_instance: CodeDistributor | None = None


def get_code_distributor(
    repo_path: str = DEFAULT_REPO_PATH,
) -> CodeDistributor:
    """Get or create the CodeDistributor singleton."""
    global _distributor_instance
    if _distributor_instance is None:
        _distributor_instance = CodeDistributor(repo_path=repo_path)
    return _distributor_instance
