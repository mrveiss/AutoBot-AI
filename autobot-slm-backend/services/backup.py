# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
SLM Backup Service

Handles backup execution, verification, and restore operations
for stateful services (Redis, PostgreSQL, etc).
"""

from __future__ import annotations

import asyncio
import functools
import logging
import os
import re
import shlex
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.security.path_validator import require_path_string
from autobot_shared.ssot_ssh import effective_ssh_port, effective_ssh_user
from config import settings
from models.database import Backup, BackupServiceType, BackupStatus, Node
from services.backup_checksum import backup_file_checksum
from services.backup_file import (
    check_stored_backup,
    fail_backup,
    file_on_server,
    record_copied_backup,
    remove_server_file,
    shown_output,
)
from services.backup_jobs import may_still_start, node_has_restore, removal_running, removals, removing
from services.backup_ssh import run_command, scp_download_command, ssh_base_command
from services.redis_cli_auth import RedisCliAuth, config_get_values, redis_cli_auth
from services.redis_restore import restore_redis_backup
from services.redis_save import save_redis_data

logger = logging.getLogger(__name__)

_SHA256 = re.compile(r"[0-9a-f]{64}")
_NODE_STAGING_DIR = "/tmp"  # where a dump lies on the node until it is copied


def _pg_dump_command(remote_path: str) -> str:
    """The shell line that dumps the cluster to *remote_path* on the node, and fails when the dump does (#24395).

    Without ``pipefail`` a pipe ends the way ``gzip`` does. Not every login shell knows it, so bash is named.
    The dump is readable by its owner only, who is the SSH user that fetches it: that user's shell creates it.
    """
    script = (
        'set -o pipefail; umask 077; sudo su - postgres -c "pg_dumpall --clean --if-exists" '
        f"| gzip > {remote_path}.partial && mv {remote_path}.partial {remote_path}"
    )
    return f"bash -c {shlex.quote(script)}"


# Last-resort value if settings.backup_dir turns out to be unusable
# (#14217). Kept textually identical to config.py's Settings.backup_dir
# default — not a second, independent literal — so the drift between two
# defaults that #13307 fixed can't reappear. Never applies during normal
# operation: Settings (pydantic BaseSettings) always coerces backup_dir to
# a real Path.
_FALLBACK_BACKUP_DIR = Path(os.getenv("SLM_BACKUP_DIR", "/var/lib/slm/backups"))


def _resolve_backup_storage_dir() -> Path:
    """Validate settings.backup_dir before it becomes a directory (#14217).

    ``Path()`` never raises for a non-path value: a ``MagicMock``'s default
    ``__fspath__`` embeds ``/`` separators and silently becomes a real,
    multi-component path the moment something ``mkdir()``s it. Reject here,
    before that happens, instead of handing it straight to ``Path()``.
    """
    try:
        return Path(require_path_string(settings.backup_dir, context="settings.backup_dir"))
    except (TypeError, ValueError) as exc:
        logger.error("settings.backup_dir is not a usable path (%s); using the configured default.", exc)
        return _FALLBACK_BACKUP_DIR


# Backup storage directory.
#
# #13307: the `hasattr` fallback was dead code — `settings` has always defined
# `backup_dir` — so the /var/lib/slm/backups written here never applied and the
# real destination was config.py's `~/slm-backups`. Two files naming different
# defaults, with the unreachable one being the correct answer. `settings` is now
# the single source and already resolves to /var/lib/slm/backups.
BACKUP_STORAGE_DIR = _resolve_backup_storage_dir()


class BackupService:
    """Manages backup operations for stateful services."""

    @staticmethod
    def _ensure_storage_dir() -> bool:
        """Create the backup directory if we can. Returns whether it is usable.

        Best-effort, never fatal (#13307): the slm_manager role creates the directory, which is root's until then.
        It is a file call, so run it in a thread; nothing runs it at import.
        """
        try:
            BACKUP_STORAGE_DIR.mkdir(parents=True, exist_ok=True)
            return True
        except OSError as exc:
            logger.warning(
                "Backup storage directory %s is not usable (%s). The slm_manager "
                "ansible role creates it with the right ownership; backups will "
                "fail until it exists.",
                BACKUP_STORAGE_DIR,
                exc,
            )
            return False

    async def _mark_backup_in_progress(self, db: AsyncSession, backup_id: str) -> "Backup" | None:
        """Mark backup as in_progress and return record. Helper for execute_redis_backup. Ref: #1088."""
        result = await db.execute(select(Backup).where(Backup.backup_id == backup_id))
        backup = result.scalar_one_or_none()
        if backup:
            backup.status = BackupStatus.IN_PROGRESS.value
            backup.started_at = datetime.now(timezone.utc)
            await db.commit()
        return backup

    async def execute_redis_backup(
        self,
        db: AsyncSession,
        backup_id: str,
        node: Node,
    ) -> Tuple[bool, str]:
        """Execute a Redis backup with BGSAVE and checksum verification. Ref: #1088."""
        host = node.ip_address
        ssh_user = effective_ssh_user(node.ssh_user)
        ssh_port = effective_ssh_port(node.ssh_port)

        backup = await self._mark_backup_in_progress(db, backup_id)
        if not backup:
            return False, "Backup not found"
        if node_has_restore(backup.node_id):  # none can start from here on: this job holds the node
            return await self._fail_backup(db, backup, "A restore is running on this node; try again when it has ended")

        try:
            auth, rdb_path = await self._discover_redis_config(host, ssh_user, ssh_port)
            if rdb_path is None:
                return await self._fail_backup(db, backup, "Redis did not say where it keeps its data")

            logger.info("Starting Redis BGSAVE on %s", host)
            ask = functools.partial(self._ask_redis, (host, ssh_user, ssh_port), auth)
            if reason := await save_redis_data(ask):
                return await self._fail_backup(db, backup, reason)

            return await self._store_backup(db, backup, (host, ssh_user, ssh_port), rdb_path)

        except asyncio.TimeoutError:
            return await self._fail_backup(db, backup, "Backup timed out")
        except Exception as e:
            logger.exception("Backup error: %s", e)
            return await self._fail_backup(db, backup, "Backup operation failed")

    async def execute_postgres_backup(
        self,
        db: AsyncSession,
        backup_id: str,
        node: Node,
    ) -> Tuple[bool, str]:
        """Execute a full PostgreSQL cluster dump (#13307).

        Until this existed the Backups page created something called a backup
        that contained only Redis. PostgreSQL holds users, LLC work items and
        chat/session data — a restore would not bring any of it back, and you
        would find that out during recovery.

        The dump command mirrors ``roles/postgresql/templates/autobot-pg-backup.sh.j2``
        exactly: ``su - postgres -c "pg_dumpall --clean --if-exists" | gzip``.
        Same mechanism, so there is one way this cluster is dumped and no
        password is ever embedded — postgres authenticates over the local socket
        as its own user.
        """
        host = node.ip_address
        ssh_user = effective_ssh_user(node.ssh_user)
        ssh_port = effective_ssh_port(node.ssh_port)

        backup = await self._mark_backup_in_progress(db, backup_id)
        if not backup:
            return False, "Backup not found"

        remote_path = f"{_NODE_STAGING_DIR}/slm-pg-{backup_id}.sql.gz"

        try:
            # Dump to a .partial first and rename, so an interrupted run never
            # leaves a half-written dump that the copy step could pick up —
            # same guarantee the scheduled script gives.
            logger.info("Starting pg_dumpall on %s", host)
            dump_cmd = self._build_ssh_command(host, ssh_user, ssh_port, _pg_dump_command(remote_path))
            success, output = await self._run_command(dump_cmd, timeout=1800)
            if not success:
                return await self._fail_backup(db, backup, f"pg_dumpall failed: {shown_output(output)}")

            return await self._store_backup(db, backup, (host, ssh_user, ssh_port), remote_path, suffix=".sql.gz")

        except asyncio.TimeoutError:
            return await self._fail_backup(db, backup, "Backup timed out")
        except Exception as e:
            logger.exception("Postgres backup error: %s", e)
            return await self._fail_backup(db, backup, "Backup operation failed")
        finally:
            # The staged dump is a full copy of the cluster sitting in /tmp on
            # the node. Leaving it there on every backup would fill the disk and
            # expose the data outside the backup store.
            await self._remove_remote_file(host, ssh_user, ssh_port, remote_path)

    async def _remove_remote_file(self, host: str, ssh_user: str, ssh_port: int, path: str) -> None:
        """Best-effort cleanup of a staged file on a node (#13307)."""
        try:
            cmd = self._build_ssh_command(host, ssh_user, ssh_port, f"rm -f {path} {path}.partial")
            await self._run_command(cmd, timeout=30)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not remove staged file %s on %s: %s", path, host, exc)

    async def execute_restore(self, db: AsyncSession, backup_id: str, target_node: Node) -> Tuple[bool, str]:
        """Restore a Redis backup to a target node; any other type is refused before Redis is touched (#19455).

        Returns (success, message). The work is in services/redis_restore.py.
        """
        result = await db.execute(select(Backup).where(Backup.backup_id == backup_id))
        backup = result.scalar_one_or_none()
        if not backup:
            return False, "Backup not found"

        if backup.status != BackupStatus.COMPLETED.value:
            return False, f"Cannot restore backup in status: {backup.status}"
        if not BackupServiceType.is_restorable(backup.service_type):
            return False, f"A {backup.service_type} backup cannot be restored over Redis"
        await db.commit()  # the rows are read: no transaction stays open for as long as the restore runs (#24387)
        return await restore_redis_backup(backup, target_node, BACKUP_STORAGE_DIR)

    async def verify_backup_integrity(
        self,
        backup_id: str,
    ) -> Dict:
        """Verify a backup's integrity by checking its checksum.

        Returns verification result with details.
        """
        from services.database import db_service

        async with db_service.session() as db:
            result = await db.execute(select(Backup).where(Backup.backup_id == backup_id))
            backup = result.scalar_one_or_none()
            if not backup:
                return {"valid": False, "error": "Backup not found"}

            return await check_stored_backup(backup, BACKUP_STORAGE_DIR)

    async def _ask_redis(self, ssh: Tuple[str, str, int], auth: RedisCliAuth, *commands: str) -> Tuple[bool, str]:
        """Run Redis *commands* on the node (*ssh*: host, user, port); (success, output)."""
        return await self._run_command(
            self._build_ssh_command(*ssh, auth.remote(*commands)), timeout=30, stdin=auth.stdin
        )

    async def _fail_backup(self, db: AsyncSession, backup: Backup, error: str) -> Tuple[bool, str]:
        """Mark backup as failed and return error."""
        return await fail_backup(db, backup, error)

    def _build_ssh_command(self, host: str, user: str, port: int, command: str) -> list:
        """Build SSH command list."""
        return [*ssh_base_command(host, user, port), command]

    async def _run_command(self, cmd: list, timeout: int = 60, stdin: bytes | None = None) -> Tuple[bool, str]:
        """Run a command and return (success, output); *stdin* is written to its standard input."""
        return await run_command(cmd, timeout, stdin)

    async def _calculate_checksum(self, path: Path) -> str | None:
        """Calculate SHA256 checksum of a file."""
        return await backup_file_checksum(path)

    async def _discover_redis_config(self, host: str, ssh_user: str, ssh_port: int) -> Tuple[RedisCliAuth, str | None]:
        """Resolve Redis authentication and discover the RDB file path.

        Helper for execute_redis_backup (Issue #665). The credential comes from its
        canonical source via redis_cli_auth(), not from grepping the node's
        redis.conf, which roles/redis never renders (#16625 names the path).

        Returns (auth, rdb_path). The path is None when Redis did not give it: a guessed one may hold an old
        dump, which would be taken for the new backup (#24395).
        """
        auth = redis_cli_auth()

        # Get Redis data directory and filename
        config_cmd = self._build_ssh_command(
            host, ssh_user, ssh_port, auth.remote("CONFIG GET dir", "CONFIG GET dbfilename")
        )
        success, config_output = await self._run_command(config_cmd, timeout=15, stdin=auth.stdin)

        values = config_get_values(config_output, "dir", "dbfilename") if success else {}
        if not (values.get("dir") and values.get("dbfilename")):
            return auth, None
        rdb_path = f"{values['dir']}/{values['dbfilename']}"
        logger.info("Redis RDB path discovered: %s", rdb_path)
        return auth, rdb_path

    async def _get_remote_file_info(
        self, host: str, ssh_user: str, ssh_port: int, rdb_path: str
    ) -> Tuple[int, str | None]:
        """Get a remote file's size and checksum.

        Helper for execute_redis_backup (Issue #665); also used by the Postgres
        path (#13307), which is why it is no longer named for RDB files.

        Returns (size_bytes, checksum). Both are the last line of the output: on a first connection ssh writes a
        warning above it. Anything there that is no sha256 gives no checksum.
        """
        quoted = shlex.quote(rdb_path)

        # Get file size
        size_cmd = self._build_ssh_command(
            host,
            ssh_user,
            ssh_port,
            f"stat -c '%s' {quoted} 2>/dev/null || echo '0'",
        )
        success, size_output = await self._run_command(size_cmd, timeout=15)
        size_bytes = 0
        if success:
            size_str = size_output.strip().split("\n")[-1]
            if size_str.isdigit():
                size_bytes = int(size_str)

        # Calculate remote checksum
        checksum_cmd = self._build_ssh_command(
            host,
            ssh_user,
            ssh_port,
            f"sha256sum {quoted} 2>/dev/null | cut -d' ' -f1",
        )
        success, checksum = await self._run_command(checksum_cmd, timeout=60)
        checksum = checksum.strip().split("\n")[-1].strip()

        return size_bytes, checksum if success and _SHA256.fullmatch(checksum) else None

    async def _copy_backup_to_storage(
        self,
        host: str,
        ssh_user: str,
        ssh_port: int,
        rdb_path: str,
        backup_id: str,
        suffix: str = ".rdb",
    ) -> Tuple[bool, Path, str]:
        """Copy a backup file from the remote host to local storage via SCP.

        Helper for execute_redis_backup (Issue #665). ``suffix`` exists because
        the Postgres path stores ``.sql.gz`` (#13307) — the extension used to be
        hardcoded to ``.rdb``, which would have labelled every Postgres dump as
        a Redis one.

        Returns (success, backup_path, error_output).
        """
        if not await asyncio.to_thread(self._ensure_storage_dir):
            return (
                False,
                BACKUP_STORAGE_DIR / backup_id,
                f"Backup storage directory {BACKUP_STORAGE_DIR} is not writable",
            )

        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        backup_filename = f"{backup_id}_{timestamp}{suffix}"
        backup_path = BACKUP_STORAGE_DIR / backup_filename

        scp_cmd = scp_download_command(host, ssh_user, ssh_port, rdb_path, str(backup_path))
        success, scp_output = await self._run_command(scp_cmd, timeout=300)
        return success, backup_path, scp_output

    async def _store_backup(
        self, db: AsyncSession, backup: Backup, ssh: Tuple[str, str, int], remote_path: str, suffix: str = ".rdb"
    ) -> Tuple[bool, str]:
        """Copy *remote_path* from the node (*ssh*: host, user, port) and record what came of it (#24375).

        Returns (success, message).
        """
        ask_node = functools.partial(self._get_remote_file_info, *ssh, remote_path)
        size_bytes, original = await ask_node()
        if size_bytes == 0:
            return await self._fail_backup(
                db, backup, "The file to back up is missing, empty or not readable on the node"
            )
        copied = await self._copy_backup_to_storage(*ssh, remote_path, backup.backup_id, suffix=suffix)
        return await record_copied_backup(db, backup, copied, original, ask_node)

    # ------------------------------------------------------------------
    # Deletion and retention (#13307)
    #
    # Before this there was no delete route at all — `@router.delete` count in
    # api/stateful.py was 0 — so nothing in the system could reclaim space, and
    # the destination was a home directory on the root filesystem. Retention was
    # not a missing convenience; it was unimplementable.
    # ------------------------------------------------------------------

    async def delete_backup(self, db: AsyncSession, backup_id: str) -> Tuple[bool, str]:
        """Delete a backup record and the file it points at.

        The record is removed even when the file is already gone: a row pointing
        at a missing file is exactly what a half-finished cleanup leaves behind,
        and refusing to delete it would make the state unrecoverable through the
        API — which is the situation #13307 is about.

        The backup is held from before the first question until file and row are gone (#24427), so no restore of it
        is accepted meanwhile. A commit that fails leaves the row without its file; deleting it again removes it.
        """
        job_held = may_still_start(backup_id)  # before the read, see services/backup_jobs.py
        with removing(backup_id) as held:
            if not held:
                if removal_running(backup_id):
                    return False, "Backup is already being deleted"
                return False, "Backup is being restored"  # #24367

            result = await db.execute(select(Backup).where(Backup.backup_id == backup_id))
            backup = result.scalar_one_or_none()
            if not backup:
                return False, "Backup not found"
            if backup.status == BackupStatus.IN_PROGRESS.value:
                return False, "Backup is in progress"
            if job_held and backup.status == BackupStatus.PENDING.value:  # #24267
                return False, "Backup is about to start"

            await self._unlink_backup_file(backup)
            await db.delete(backup)
            await db.commit()
        logger.info("Backup %s deleted", backup_id)
        return True, "Backup deleted"

    async def _unlink_backup_file(self, backup: Backup) -> None:
        """Remove a backup's file on the server, if the path it records is one of ours (``file_on_server``).

        Entries from before #24375 hold the REMOTE path when the copy to SLM storage failed — for Redis that
        is the live ``/var/lib/redis/dump.rdb`` on the target node, and deleting it would destroy the data the
        backup exists to protect. The caller holds the backup (``removing``).
        """
        if not backup.backup_path:
            return
        path = file_on_server(backup, BACKUP_STORAGE_DIR)
        if path is None:
            logger.info(
                "Backup %s holds a path on its node (%s) — record removed, file left alone",
                backup.backup_id,
                backup.backup_path,
            )
            return

        await remove_server_file(path)

    async def _prune(self, db: AsyncSession, backup: Backup, keep: int) -> bool:
        """Remove one backup that retention selected; False when it is in use, gone, or no longer due.

        *keep* is how many newer backups must stay for this one to go. Each has its own commit: one that fails
        leaves only this row without its file, and the rest untouched.
        """
        backup_id = backup.backup_id
        with removing(backup_id) as held:  # refused while restored (#24367) or deleted: the next run takes it
            if not held or not await self._still_due(db, backup, keep):
                return False
            await self._unlink_backup_file(backup)
            await db.delete(backup)
            await db.commit()
        return True

    async def _still_due(self, db: AsyncSession, backup: Backup, keep: int) -> bool:
        """Whether *backup* is still there, with *keep* newer ones that are there and not being removed (#24427)."""
        while True:  # again when a removal began during the look: what it saw may be gone
            begun, leaving = removals()
            listed = await self._completed_stored(db, backup.node_id, backup.service_type)
            if removals()[0] == begun:
                break
        ids = [row.backup_id for row in listed]
        if backup.backup_id not in ids:
            return False
        return sum(newer not in leaving for newer in ids[: ids.index(backup.backup_id)]) >= keep

    async def _completed_stored(self, db: AsyncSession, node_id: str, service_type: str) -> list[Backup]:
        """The completed backups of (node, service_type) that have a stored file, newest first."""
        result = await db.execute(
            select(Backup)
            .where(
                Backup.node_id == node_id,
                Backup.service_type == service_type,
                Backup.status == BackupStatus.COMPLETED.value,
            )
            .order_by(Backup.created_at.desc())
        )
        rows = result.scalars().all()
        stored = await asyncio.to_thread(self._stored_here, [row.backup_path for row in rows])
        return [row for row, here in zip(rows, stored) if here]

    @staticmethod
    def _stored_here(recorded: list[str | None]) -> list[bool]:
        """Per recorded path, whether its file lies in today's storage directory (#24375). Runs in a thread.

        One without a file counts as little as a failed one and is not pruned. A file the server keeps elsewhere
        is from before the storage directory changed: it is neither counted nor removed without being asked.
        """
        paths = (Path(path or "") for path in recorded)
        return [path.is_relative_to(BACKUP_STORAGE_DIR) and path.is_file() for path in paths]

    async def apply_retention(
        self,
        db: AsyncSession,
        node_id: str,
        service_type: str,
        keep_count: int | None = None,
        max_age_days: int | None = None,
    ) -> list[str]:
        """Prune old backups for one (node, service_type), newest kept.

        Returns the backup_ids removed. Both dimensions are independent and
        either can be disabled with 0; a backup is pruned if *either* rule
        selects it.

        Only ``completed`` backups are counted toward ``keep_count``. Counting
        failed ones would let a run of failures evict the last good backup,
        which is the one moment it matters.
        """
        keep_count = settings.backup_retention_count if keep_count is None else keep_count
        max_age_days = settings.backup_retention_days if max_age_days is None else max_age_days

        completed = await self._completed_stored(db, node_id, service_type)

        # With each, how many newer ones must still be there when it goes: none for one that is too old.
        doomed = {b.backup_id: (b, keep_count) for b in completed[keep_count:]} if keep_count > 0 else {}

        if max_age_days > 0:
            cutoff = datetime.now(timezone.utc) - timedelta(days=max_age_days)
            for backup in completed:
                created = backup.created_at
                if created is None:
                    continue
                if created.tzinfo is None:
                    created = created.replace(tzinfo=timezone.utc)
                if created < cutoff:
                    doomed[backup.backup_id] = (backup, 0)

        removed = [backup_id for backup_id, due in doomed.items() if await self._prune(db, *due)]

        if removed:
            logger.info(
                "Retention pruned %d backup(s) for node=%s service=%s (keep=%d, max_age_days=%d)",
                len(removed),
                node_id,
                service_type,
                keep_count,
                max_age_days,
            )
        return sorted(removed)


# Global service instance
backup_service = BackupService()
