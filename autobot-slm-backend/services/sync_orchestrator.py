# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Sync Orchestrator Service (Issue #779).

Orchestrates code distribution from code-source through SLM to fleet nodes.
"""

import asyncio
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.env_utils import env_float_clamped
from autobot_shared.ssot_config import config
from autobot_shared.ssot_ssh import effective_ssh_port, effective_ssh_user
from autobot_shared.subprocess_reap import communicate_or_kill, kill_and_reap, wait_or_kill
from models.database import Node, NodeCodeSource, NodeRole, Role, RoleStatus
from services.code_tree_lock import CodeTreeBusy, record_sync, tree_for_writing
from services.database import db_service
from services.deploy_artifacts import RSYNC_NEVER_WORLD_WRITABLE, rsync_artifact_excludes
from services.pending_role_provisioning import provisioner_holds
from services.post_sync_timeouts import POST_SYNC_TIMEOUT_S
from services.process_group import KILL_GRACE_S
from services.role_shared_sync import sync_sources
from services.ssh_utils import _ssh_key_usable, ssh_destination_args, ssh_remote_path

logger = logging.getLogger(__name__)


class SyncNodeContext:
    """Context object for sync_role_files operation.

    Helper for sync_role_files (Issue #665).
    """

    def __init__(self):
        self.node_ip: str = ""
        self.node_user: str = effective_ssh_user()
        self.node_port: int = effective_ssh_port()
        self.source_paths: list = []
        self.target_path: str = ""
        self.post_sync_cmd: str | None = None
        self.auto_restart: bool = False
        self.systemd_service: list[str] | None = None  # #16025: a role can own >1 unit


# Code cache directory
from autobot_shared.git_probe import start_git

#: Bound on the checkout that puts a detached code_source back on its branch (#20214).
BRANCH_CHECKOUT_TIMEOUT_S = env_float_clamped("SLM_BRANCH_CHECKOUT_TIMEOUT_S", 60.0, min_v=1.0, positive_finite=True)
CODE_CACHE_DIR = Path(os.environ.get("SLM_CODE_CACHE", "/var/lib/slm/code-cache"))

SSH_KEY_PATH = config.path.ssh_key_path  # canonical inter-node key (#12429)


class SyncOrchestrator:
    """Orchestrates role-based code distribution."""

    def __init__(self):
        self.cache_dir = CODE_CACHE_DIR
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    async def _get_node_and_role_info(self, node_id: str, role_name: str) -> Tuple[bool, str, SyncNodeContext | None]:
        """Get node and role information from database.

        Helper for sync_role_files (Issue #665).

        Returns:
            Tuple of (success, message, context) where context contains node/role info.
        """
        async with db_service.session() as db:
            node_result = await db.execute(select(Node).where(Node.node_id == node_id))
            node = node_result.scalar_one_or_none()

            if not node:
                return False, f"Node not found: {node_id}", None

            role_result = await db.execute(select(Role).where(Role.name == role_name))
            role = role_result.scalar_one_or_none()

            if not role:
                return False, f"Role not found: {role_name}", None

            if not role.source_paths or not role.target_path:  # #16025: an empty target would rsync into "/"
                return False, f"Role has no source paths or sync target: {role_name}", None

            ctx = SyncNodeContext()
            ctx.node_ip = node.ip_address
            ctx.node_user = effective_ssh_user(node.ssh_user)
            ctx.node_port = effective_ssh_port(node.ssh_port)
            ctx.source_paths = role.source_paths
            ctx.target_path = role.target_path
            ctx.post_sync_cmd = role.post_sync_cmd
            ctx.auto_restart = role.auto_restart
            ctx.systemd_service = role.systemd_service

        return True, "OK", ctx

    def _build_ssh_options(self, port: int) -> str:
        """Build SSH options string for rsync.

        Helper for sync_role_files (Issue #665).
        """
        ssh_opts = (
            "ssh -o StrictHostKeyChecking=accept-new "
            "-o UserKnownHostsFile=/dev/null "
            f"-o ConnectTimeout=30 "
            f"-p {port}"
        )
        if _ssh_key_usable(SSH_KEY_PATH):
            ssh_opts += f" -i {SSH_KEY_PATH}"
        return ssh_opts

    async def _rsync_source_path(
        self,
        cache_path: Path,
        source_path: str,
        ssh_opts: str,
        ctx: SyncNodeContext,
    ) -> Tuple[bool, str]:
        """Rsync a single source path to the target node.

        Helper for sync_role_files (Issue #665).
        """
        src = cache_path / source_path.rstrip("/")
        if not src.exists():
            # #14275: this returned success. A role whose source_paths named a
            # directory that is not in the checkout therefore reported a clean
            # sync having copied nothing — the update silently did not happen,
            # which is indistinguishable from one that did.
            logger.error("Source path not found in cache: %s", src)
            return False, f"source path not in checkout: {source_path}"

        rsync_src = f"{src}/" if source_path.endswith("/") else str(src)
        # #14275: this is a DELETE-style sync onto a live install directory, and
        # it carried no protection for host-generated state. `target_path` for
        # several roles is the same directory the ansible role builds a venv in
        # (ai-stack: /opt/autobot/autobot-ai-stack, venv at <dir>/venv), so a
        # sync whose source lacks those paths removed them.
        #
        # Only the ARTIFACT excludes (`venv`, `node_modules`, `__pycache__`,
        # `dist`, …) — deliberately NOT HOST_STATE_EXCLUDES.
        #
        # That vocabulary (`data`, `logs`, `config/`, `.env*`) describes
        # host-generated state in api/code_sync.py's component layout. Here the
        # same names are SOURCE: `autobot-backend/data/` and `config/`,
        # `autobot-frontend/config/`, `autobot-slm-backend/data/` are all tracked
        # directories a sync must deliver. Applying it here would have made the
        # update silently incomplete — the opposite of this path's job.
        #
        # Safe to omit because there is no delete flag above: this sync only adds
        # and overwrites, so host-only files are untouched whether excluded or
        # not. The artifact set stays because it protects the venv from being
        # clobbered by a repo directory of the same name.
        # #14275: NO `--delete` here. This path's job is to update a live install
        # and leave it running. `target_path` for several roles is the directory
        # the ansible role also owns — ai-stack's is /opt/autobot/autobot-ai-stack,
        # holding the venv, an ansible-generated `src/` of module symlinks and the
        # deployed app files — and a delete-style sync whose source cannot supply
        # those removes them, taking the service down until a re-provision.
        #
        # The excludes below stay as defence in depth. The ansible syncs keep
        # `--delete` because their sources DO carry the full tree (#14231); this
        # one does not, so the cost of a stale leftover file is far lower than the
        # cost of deleting a live installation.
        rsync_cmd = [
            "rsync",
            "-avz",
            RSYNC_NEVER_WORLD_WRITABLE,
            *[arg for pattern in rsync_artifact_excludes(source_path) for arg in ("--exclude", pattern)],
            "-e",
            ssh_opts,
            "--",
            rsync_src,
            ssh_remote_path(ctx.node_user, ctx.node_ip, f"{ctx.target_path}/"),
        ]

        try:
            proc = await asyncio.create_subprocess_exec(
                *rsync_cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            stdout, _ = await communicate_or_kill(proc, timeout=120)

            if proc.returncode != 0:
                output = stdout.decode("utf-8", errors="replace")
                return False, f"Sync failed for {source_path}: {output[:200]}"
            return True, "OK"

        except asyncio.TimeoutError:
            return False, f"Sync timed out for {source_path}"
        except Exception as e:
            return False, f"Sync error: {e}"

    async def _update_node_role_record(self, node_id: str, role_name: str, commit: str) -> None:
        """Update or create the NodeRole row (#665); a provisioner-held row is left alone (#22262)."""
        async with db_service.session() as db:
            role_result = await db.execute(
                select(NodeRole).where(
                    NodeRole.node_id == node_id,
                    NodeRole.role_name == role_name,
                )
            )
            node_role = role_result.scalar_one_or_none()

            if node_role and await provisioner_holds(db, node_role):
                return  # any write moves updated_at, the retry cooldown's clock
            if node_role:
                node_role.current_version = commit
                node_role.last_synced_at = datetime.now(timezone.utc)
                node_role.status = RoleStatus.ACTIVE.value
            else:
                node_role = NodeRole(
                    node_id=node_id,
                    role_name=role_name,
                    assignment_type="auto",
                    status=RoleStatus.ACTIVE.value,
                    current_version=commit,
                    last_synced_at=datetime.now(timezone.utc),
                )
                db.add(node_role)

            await db.commit()

    async def _get_source_node_info(self, db) -> Tuple[bool, str, dict | None]:
        """Get active code source and node information from database.

        Helper for pull_from_source (Issue #665).

        Returns:
            Tuple of (success, message, node_info_dict) where node_info_dict contains
            node_ip, node_user, repo_path, and commit.
        """
        # Get active code source
        result = await db.execute(select(NodeCodeSource).where(NodeCodeSource.is_active == True))  # noqa: E712
        source = result.scalar_one_or_none()

        if not source:
            return False, "No active code-source configured", None

        # Get source node info
        node_result = await db.execute(select(Node).where(Node.node_id == source.node_id))
        node = node_result.scalar_one_or_none()

        if not node:
            return False, f"Code-source node not found: {source.node_id}", None

        # Return node info
        node_info = {
            "node_ip": node.ip_address,
            "node_user": effective_ssh_user(node.ssh_user),
            "repo_path": source.repo_path,
            "branch": source.branch,
            "commit": source.last_known_commit or "latest",
        }

        return True, "OK", node_info

    def _build_rsync_command(self, node_ip: str, node_user: str, repo_path: str, cache_path: Path) -> list:
        """Build rsync command for pulling code from source node.

        Helper for pull_from_source (Issue #665).
        """
        ssh_opts = "ssh -o StrictHostKeyChecking=accept-new " "-o UserKnownHostsFile=/dev/null " "-o ConnectTimeout=30"
        if _ssh_key_usable(SSH_KEY_PATH):
            ssh_opts += f" -i {SSH_KEY_PATH}"

        return [
            "rsync",
            "-avz",
            RSYNC_NEVER_WORLD_WRITABLE,
            "--delete",
            "--exclude",
            ".git",
            "--exclude",
            "__pycache__",
            "--exclude",
            "*.pyc",
            "--exclude",
            "node_modules",
            "--exclude",
            "venv",
            "--exclude",
            ".venv",
            "-e",
            ssh_opts,
            "--",
            ssh_remote_path(node_user, node_ip, f"{repo_path}/"),
            f"{cache_path}/",
        ]

    async def _get_current_git_commit(self, node_ip: str, node_user: str, repo_path: str) -> str | None:
        """Get current git commit from source node via SSH.

        Helper for pull_from_source.

        Args:
            node_ip: Source node IP address
            node_user: SSH user for source node
            repo_path: Path to git repository on source node

        Returns:
            Full 40-character commit hash, or None if failed
        """
        ssh_cmd = [
            "ssh",
            "-o",
            "StrictHostKeyChecking=accept-new",
            "-o",
            "ConnectTimeout=10",
        ]
        if _ssh_key_usable(SSH_KEY_PATH):
            ssh_cmd.extend(["-i", SSH_KEY_PATH])

        ssh_cmd.extend(
            [
                *ssh_destination_args(node_user, node_ip),
                f"git -C {repo_path} rev-parse HEAD 2>/dev/null || echo ''",
            ]
        )

        try:
            proc = await asyncio.create_subprocess_exec(
                *ssh_cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await communicate_or_kill(proc, timeout=15)

            if proc.returncode != 0:
                logger.warning(
                    "Failed to get git commit from %s: %s",
                    node_ip,
                    stderr.decode("utf-8", errors="replace")[:200],
                )
                return None

            commit = stdout.decode("utf-8", errors="replace").strip()
            if len(commit) == 40 and commit.isalnum():
                return commit

            logger.warning("Invalid git commit format from %s: %s", node_ip, commit)
            return None

        except asyncio.TimeoutError:
            logger.warning("Timeout getting git commit from %s", node_ip)
            return None
        except Exception as e:
            logger.warning("Error getting git commit from %s: %s", node_ip, e)
            return None

    async def _update_code_source_commit(self, db: "AsyncSession", commit: str) -> None:
        """Update active code source with new commit hash.

        Helper for pull_from_source.

        Args:
            db: Database session
            commit: New commit hash to set
        """
        result = await db.execute(select(NodeCodeSource).where(NodeCodeSource.is_active == True))  # noqa: E712
        source = result.scalar_one_or_none()

        if source:
            source.last_known_commit = commit
            await db.commit()
            logger.info("Updated NodeCodeSource commit to %s", commit[:12])

    async def _run_rsync(
        self,
        rsync_cmd: list,
        commit: str,
        node_ip: str,
        cache_path: Path,
    ) -> Tuple[bool, str, str | None]:
        """Execute rsync to pull code to cache. Helper for pull_from_source. Ref: #1088."""
        try:
            logger.info("Pulling code from %s to cache (commit: %s)", node_ip, commit[:12])
            proc = await asyncio.create_subprocess_exec(
                *rsync_cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            stdout, _ = await communicate_or_kill(proc, timeout=POST_SYNC_TIMEOUT_S)
            if proc.returncode != 0:
                output = stdout.decode("utf-8", errors="replace")
                logger.error("Pull failed: %s", output[:500])
                return False, f"Pull failed: {output[:200]}", None
            logger.info("Code pulled to cache: %s", cache_path)
            return True, f"Code cached at {commit[:12]}", commit
        except asyncio.TimeoutError:
            return False, "Pull timed out", None
        except Exception as e:
            logger.error("Pull error: %s", e)
            return False, "Pull operation failed", None

    def _is_local_source(self, node_ip: str) -> bool:
        """Return True if the code-source node is this machine (#1194, #2759).

        Delegates to ``autobot_shared.network_utils.is_local_ip`` which uses
        the most robust detection strategy: ``ip addr`` enumeration plus the
        ``settings.external_url`` hostname fallback.
        """
        from autobot_shared.network_utils import is_local_ip

        return is_local_ip(node_ip)

    async def _git_pull_local(self, repo_path: str, branch: str) -> Tuple[bool, str]:
        """Run git pull origin <branch> in a local repo. Helper for #1194.

        A rollback leaves code_source on the chosen commit, detached (#20214); a pull cannot run from
        there, so it is put back on the branch first. A no-op when it is already on one.
        """
        try:
            await self._return_to_branch(repo_path, branch)
            proc = await start_git("-C", repo_path, "pull", "origin", branch, stderr=asyncio.subprocess.STDOUT)
            stdout, _ = await communicate_or_kill(proc, timeout=120, process_group=True, terminate_first=True)
            output = stdout.decode("utf-8", errors="replace")
            if proc.returncode != 0:
                logger.error("git pull failed in %s: %s", repo_path, output[:300])
                return False, f"git pull failed: {output[:200]}"
            logger.info("git pull succeeded in %s: %s", repo_path, output[:80])
            return True, output[:100]
        except asyncio.TimeoutError:
            return False, "git pull timed out"
        except Exception as e:
            logger.error("git pull error in %s: %s", repo_path, e)
            return False, "git pull failed"

    async def _return_to_branch(self, repo_path: str, branch: str) -> None:
        """Check out *branch* when the repo's HEAD is detached; the tree is clean (the executor resets it)."""
        head = await start_git(
            "-C",
            repo_path,
            *("symbolic-ref", "-q", "HEAD"),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        if await wait_or_kill(head, timeout=10) == 0:
            return
        logger.info("code_source HEAD is detached; checking out %s before the pull (#20214)", branch)
        # its own session, so a hung checkout hook that holds the pipe dies with git on a timeout (no orphan)
        proc = await start_git(
            "-C", repo_path, "checkout", branch, stderr=asyncio.subprocess.STDOUT, start_new_session=True
        )
        try:
            await asyncio.wait_for(proc.communicate(), timeout=BRANCH_CHECKOUT_TIMEOUT_S)
        except asyncio.TimeoutError:
            await kill_and_reap(proc, process_group=True, terminate_first=True, bounded=True, grace=KILL_GRACE_S)
            raise

    async def _get_local_git_commit(self, repo_path: str) -> str | None:
        """Get git HEAD commit from a local repo without SSH. Helper for #1194."""
        try:
            proc = await start_git("-C", repo_path, "rev-parse", "HEAD")
            stdout, _ = await communicate_or_kill(proc, timeout=10)
            commit = stdout.decode("utf-8", errors="replace").strip()
            if len(commit) == 40 and commit.isalnum():
                return commit
            logger.warning("Unexpected git HEAD output: %s", commit[:50])
            return None
        except Exception as e:
            logger.warning("Could not get local git commit: %s", e)
            return None

    def _build_local_rsync_command(self, repo_path: str, cache_path: Path) -> list:
        """Build rsync command for local-to-local copy (no SSH). Helper for #1194."""
        return [
            "rsync",
            "-avz",
            RSYNC_NEVER_WORLD_WRITABLE,
            "--delete",
            "--exclude",
            ".git",
            "--exclude",
            "__pycache__",
            "--exclude",
            "*.pyc",
            "--exclude",
            "node_modules",
            "--exclude",
            "venv",
            "--exclude",
            ".venv",
            f"{repo_path}/",
            f"{cache_path}/",
        ]

    async def _fetch_and_update_commit(self, db: AsyncSession, node_info: dict, is_local: bool) -> str:
        """Fetch current commit from source and update DB if it changed. Helper for #1194."""
        if is_local:
            current_commit = await self._get_local_git_commit(node_info["repo_path"])
        else:
            current_commit = await self._get_current_git_commit(
                node_info["node_ip"], node_info["node_user"], node_info["repo_path"]
            )
        if not current_commit:
            logger.warning("Could not get git commit, using database value")
            return node_info["commit"]
        if current_commit != node_info["commit"]:
            logger.info(
                "Updating code source commit: %s -> %s",
                node_info["commit"][:12],
                current_commit[:12],
            )
            await self._update_code_source_commit(db, current_commit)
            node_info["commit"] = current_commit
        return current_commit

    async def pull_from_source(self, wait_s: float | None = None) -> Tuple[bool, str, str | None]:
        """Pull code from code-source node to SLM cache. Ref: #1088, #1194.

        When code source is local, runs git pull first to update from GitHub.
        When remote, uses SSH rsync as before.
        """
        async with db_service.session() as db:
            success, msg, node_info = await self._get_source_node_info(db)
            if not success:
                return False, msg, None
        is_local = self._is_local_source(node_info["node_ip"])
        try:  # #14570: this host's own checkout must not change under a running playbook
            async with tree_for_writing(Path(node_info["repo_path"]) if is_local else None, "code pull", wait_s=wait_s):
                return await self._pull_from(node_info, is_local)
        except CodeTreeBusy as exc:
            return False, str(exc), None

    async def _pull_from(self, node_info: dict, is_local: bool) -> Tuple[bool, str, str | None]:
        """Update the source, record its commit and copy it to the cache. Helper for pull_from_source."""
        async with db_service.session() as db:
            if is_local:
                # Update the git clone first, then read new HEAD (#1194)
                ok, pull_msg = await self._git_pull_local(node_info["repo_path"], node_info["branch"])
                record_sync(Path(node_info["repo_path"]), None if ok else pull_msg)  # #14570: later runs report it
                if not ok:
                    return False, pull_msg, None

            await self._fetch_and_update_commit(db, node_info, is_local)

        commit = node_info["commit"]
        cache_path = self.cache_dir / commit
        if is_local:
            rsync_cmd = self._build_local_rsync_command(node_info["repo_path"], cache_path)
        else:
            rsync_cmd = self._build_rsync_command(
                node_info["node_ip"],
                node_info["node_user"],
                node_info["repo_path"],
                cache_path,
            )
        return await self._run_rsync(rsync_cmd, commit, node_info["node_ip"], cache_path)

    async def sync_role_files(
        self, node_id: str, role_name: str, commit: str
    ) -> Tuple[bool, str, SyncNodeContext | None]:
        """Rsync a role's source paths to a node (Issue #665); post-sync work is NOT done here.

        #17455: post-sync commands and restarts run once per node, as one ordered plan
        (api/node_post_sync.py -> services/post_sync_plan_runner.py), so there is a
        single execution path. Returns (success, message, context).
        """
        success, msg, ctx = await self._get_node_and_role_info(node_id, role_name)
        if not success:
            return False, msg, None
        cache_path = self.cache_dir / commit
        if not cache_path.exists():
            return False, f"Commit not cached: {commit}", None

        ssh_opts = self._build_ssh_options(ctx.node_port)
        for source_path, sent in sync_sources(role_name, ctx):
            success, msg = await self._rsync_source_path(cache_path, source_path, ssh_opts, sent)
            if not success:
                return False, msg, None
        return True, "OK", ctx

    async def record_role_synced(self, node_id: str, role_name: str, commit: str) -> None:
        """Record *commit* as the role's version on the node, once its post-sync plan succeeded."""
        await self._update_node_role_record(node_id, role_name, commit)
        logger.info("Synced %s to %s (commit: %s)", role_name, node_id, commit[:12])


# Singleton
_orchestrator: SyncOrchestrator | None = None


def get_sync_orchestrator() -> SyncOrchestrator:
    """Get or create sync orchestrator singleton."""
    global _orchestrator
    if _orchestrator is None:
        _orchestrator = SyncOrchestrator()
    return _orchestrator
