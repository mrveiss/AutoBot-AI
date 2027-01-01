# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Put a stored Redis backup back on its node, or leave the node as it was (#24367).

Everything that can go wrong without Redis noticing happens while it still runs: the stored
file is checked, Redis is asked where its data is, and the file is copied next to that data
under a name of its own and compared again. Only then is Redis stopped, for two renames and
a start. From the stop on, whatever fails, raises or is cancelled ends in the same place:
Redis is started again on the data it had, and the answer says whether that worked.

The data Redis had stays on the node under ``<data file>.before-restore-<token>`` after a
restore that worked. Nothing here or elsewhere in the SLM removes it: the operator does.
"""

from __future__ import annotations

import asyncio
import re
import shlex
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Tuple

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_ssh import effective_ssh_port, effective_ssh_user
from services.backup_checksum import backup_file_checksum
from services.backup_ssh import COMMAND_TIMED_OUT, run_command, scp_upload_command, ssh_base_command, systemctl_redis
from services.redis_cli_auth import config_get_values, redis_cli_auth
from services.role_units import REDIS_UNIT

if TYPE_CHECKING:
    from models.database import Backup, Node

logger = get_logger(__name__)

#: Longest time for each long step: the copy, its checksum, and Redis loading its data after a start.
RESTORE_STEP_TIMEOUT_S = env_int_clamped("AUTOBOT_SLM_REDIS_RESTORE_STEP_TIMEOUT_S", 300, min_v=10, max_v=7200)
_SHORT_COMMAND_TIMEOUT_S = 30  # seconds; what every file command on the node has had
_REDIS_CLI_TIMEOUT_S = 15  # seconds; the same value the backup's redis-cli calls use
_LOADING_POLL_S = 3  # seconds between two questions while Redis loads its data
_RECOVERY_TRIES = 3  # a lost connection or a cancel uses one up
_RECOVERY_PAUSE_S = 5  # seconds before the next try
_UPLOAD_PARENT = "/tmp"  # the upload gets a fresh directory of its own (0700) below it

_SHA256_LINE = re.compile(r"^\\?([0-9a-f]{64}) ", re.MULTILINE)


class _RestoreRefused(Exception):
    """A check before the stop said no; the text is for the caller. Redis was not touched."""


class _StepFailed(RuntimeError):
    """A step after Redis was asked to stop did not work; the text is for the caller."""


@dataclass(frozen=True)
class _SshTarget:
    """How the node is reached."""

    host: str
    user: str
    port: int

    def base(self) -> list:
        return ssh_base_command(self.host, self.user, self.port)

    async def run(
        self, command: str, timeout: int = _SHORT_COMMAND_TIMEOUT_S, stdin: bytes | None = None
    ) -> Tuple[bool, str]:
        """Run the shell line *command* on the node; (success, output)."""
        return await run_command([*self.base(), command], timeout=timeout, stdin=stdin)


@dataclass(frozen=True)
class _RestoreFiles:
    """The names one restore uses on the node, all in Redis's own directory so that a move is a rename."""

    data_file: str
    token: str

    @property
    def staged(self) -> str:
        """The complete copy of the backup, until it takes the data file's place."""
        return f"{self.data_file}.restore-{self.token}"

    @property
    def previous(self) -> str:
        """The data Redis had before."""
        return f"{self.data_file}.before-restore-{self.token}"

    @property
    def rejected(self) -> str:
        """The restored data, set aside because Redis did not run on it."""
        return f"{self.data_file}.failed-restore-{self.token}"

    @property
    def upload_dir(self) -> str:
        return f"{_UPLOAD_PARENT}/slm-restore-{self.token}"


async def restore_redis_backup(backup: "Backup", node: "Node", storage_dir: Path) -> Tuple[bool, str]:
    """Replace the data of *node*'s Redis with *backup*; (success, what happened).

    The caller has checked that the entry is a completed Redis backup, and holds the node (``start_restore``).
    """
    try:
        ssh = _SshTarget(node.ip_address, effective_ssh_user(node.ssh_user), effective_ssh_port(node.ssh_port))
        checksum, note = await _checked_backup_file(backup, storage_dir)
        files = await _files_of_running_redis(ssh)
        await _stage(ssh, files, backup.backup_path, checksum)
    except _RestoreRefused as refusal:
        return False, f"{refusal}. Redis was not touched"
    except Exception:
        logger.exception("Restore of backup %s failed before Redis was stopped", backup.backup_id)
        return False, "Restore operation failed. Redis was not touched"
    success, message = await _switch_over(ssh, files)
    return success, f"{message}{note}"


# --- before the stop ---------------------------------------------------------


async def _checked_backup_file(backup: "Backup", storage_dir: Path) -> Tuple[str, str]:
    """(sha256 of the stored file, a remark for the answer); refuses a file that is not there or not the backup.

    A backup whose copy to the SLM failed carries the path on the node, which is Redis's live data file and not
    the backup any more. No column says so, but only such a path lies outside the storage directory.
    """
    path = Path(backup.backup_path or "")
    if not path.is_relative_to(storage_dir):
        raise _RestoreRefused("The file of this backup is not on the server")
    checksum = await backup_file_checksum(path)
    if checksum is None:
        raise _RestoreRefused("The file of this backup is missing or cannot be read")
    if not backup.checksum:
        return checksum, ". This backup has no stored checksum, so nothing tells whether its file is unchanged"
    if checksum != backup.checksum:
        raise _RestoreRefused("The file of this backup has changed since it was made (checksum mismatch)")
    return checksum, ""


async def _files_of_running_redis(ssh: _SshTarget) -> _RestoreFiles:
    """Ask Redis where it keeps its data; refuses when it does not say, or would not load a dump at all."""
    auth = redis_cli_auth()
    names = ("dir", "dbfilename", "appendonly")
    command = auth.remote(*(f"CONFIG GET {name}" for name in names))
    ok, output = await ssh.run(command, timeout=_REDIS_CLI_TIMEOUT_S, stdin=auth.stdin)
    values = config_get_values(output, *names) if ok else {}
    directory, file_name = values.get("dir", ""), values.get("dbfilename", "")
    if not PurePosixPath(directory).is_absolute() or not file_name or "/" in file_name:
        raise _RestoreRefused("Redis on the node did not say where it keeps its data")
    if values.get("appendonly") != "no":
        raise _RestoreRefused(
            "Redis on the node keeps an append-only file. At a start it loads that file and not the restored one, "
            "so the restore would change nothing"
        )
    token = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:12]}"
    return _RestoreFiles(data_file=str(PurePosixPath(directory) / file_name), token=token)


async def _stage(ssh: _SshTarget, files: _RestoreFiles, backup_path: str, checksum: str) -> None:
    """Copy the backup beside Redis's data under its own name and compare it there; leaves nothing behind if not."""
    upload = f"{files.upload_dir}/upload.rdb"
    try:
        ok, output = await ssh.run(f"mkdir -m 700 -- {shlex.quote(files.upload_dir)}")
        if ok:
            copy = scp_upload_command(ssh.host, ssh.user, ssh.port, backup_path, upload)
            ok, output = await run_command(copy, timeout=RESTORE_STEP_TIMEOUT_S)
        if ok:
            ok, output = await ssh.run(_stage_command(files, upload), timeout=RESTORE_STEP_TIMEOUT_S)
        if not ok:
            raise _RestoreRefused(f"The backup could not be copied to the node: {output.strip()}")
        ok, output = await ssh.run(f"sudo sha256sum -- {shlex.quote(files.staged)}", timeout=RESTORE_STEP_TIMEOUT_S)
        found = _SHA256_LINE.search(output) if ok else None
        if found is None or found.group(1) != checksum:
            raise _RestoreRefused("The copy on the node is not complete (its checksum differs)")
    except BaseException:
        await _remove_own_copy(ssh, files.staged)
        raise
    finally:
        await _remove_own_copy(ssh, upload, directory=files.upload_dir)


def _stage_command(files: _RestoreFiles, upload: str) -> str:
    """Move the upload into Redis's directory: owner as that directory, mode as the present data file."""
    staged, data_file = shlex.quote(files.staged), shlex.quote(files.data_file)
    directory = shlex.quote(str(PurePosixPath(files.data_file).parent))
    return (
        f"sudo cp -- {shlex.quote(upload)} {staged} && sudo chown --reference={directory} -- {staged} && "
        f"if sudo test -e {data_file}; then sudo chmod --reference={data_file} -- {staged}; "
        f"else sudo chmod 640 -- {staged}; fi"
    )


async def _remove_own_copy(ssh: _SshTarget, path: str, directory: str | None = None) -> None:
    """Best-effort removal of a copy this restore made; the stored backup it came from is untouched."""
    command = f"sudo rm -f -- {shlex.quote(path)}"
    if directory:
        command += f"; if test -d {shlex.quote(directory)}; then rmdir -- {shlex.quote(directory)}; fi"
    try:
        ok, output = await ssh.run(command)
    except Exception as exc:  # the restore's own outcome must not be lost to its cleanup
        ok, output = False, type(exc).__name__
    if not ok:
        logger.warning("Could not remove the restore's copy %s on the node: %s", path, output.strip())


# --- from the stop on --------------------------------------------------------


async def _switch_over(ssh: _SshTarget, files: _RestoreFiles) -> Tuple[bool, str]:
    """Stop Redis, give it the staged file, start it; on any failure run it on its previous data again."""
    moved = False
    try:
        await _stop_redis_for_restore(ssh)
        moved = True  # before the command: one that is cut off here may still be carried out on the node
        kept = await _put_in_place(ssh, files)
        ok, status = await _start_and_verify_redis(ssh)
        if not ok:
            raise _StepFailed(status)
    except BaseException as exc:
        if not isinstance(exc, (_StepFailed, asyncio.CancelledError)):
            logger.exception("Restore failed after Redis was asked to stop")
        outcome = await _run_on_previous_data(ssh, files, moved)
        reason = str(exc) if isinstance(exc, _StepFailed) else "The restore was interrupted"
        logger.error("Restore failed: %s. %s", reason, outcome)
        if not isinstance(exc, Exception):
            raise
        return False, f"{reason}. {outcome}"
    logger.info("Restore completed on %s", ssh.host)
    remains = f". The data Redis had before is kept on the node as {files.previous}" if kept else ""
    return True, f"Restore completed. Redis status: {status.strip()}{remains}"


async def _stop_redis_for_restore(ssh: _SshTarget) -> None:
    """Stop Redis on the target node; raise if it will not stop (#665, #16060)."""
    logger.info("Stopping %s on %s for restore", REDIS_UNIT, ssh.host)
    ok, out = await systemctl_redis(ssh.base(), "stop")
    if not ok:  # #16060: discarded before -- see services/role_units.py
        raise _StepFailed(f"cannot restore: stop {REDIS_UNIT} on {ssh.host}: {out.strip()}")


async def _put_in_place(ssh: _SshTarget, files: _RestoreFiles) -> bool:
    """Give the staged file the data file's name; True when Redis had a data file, which is then kept.

    The previous file gets its second name first and the rename replaces it in one step, so there is no moment
    without a data file. Redis wrote it again when it stopped: what is kept is the state at the stop.
    """
    data_file, previous = shlex.quote(files.data_file), shlex.quote(files.previous)
    ok, output = await ssh.run(
        f"if sudo test -e {data_file}; then sudo ln -T -- {data_file} {previous} && echo kept; fi && "
        f"sudo mv -f -T -- {shlex.quote(files.staged)} {data_file}"
    )
    if not ok:
        raise _StepFailed(f"Failed to move backup file: {output.strip()}")
    return "kept" in output.split()


async def _start_and_verify_redis(ssh: _SshTarget) -> Tuple[bool, str]:
    """Start Redis and wait until it has loaded its data; (success, status output)."""
    logger.info("Starting Redis on %s", ssh.host)
    success, output = await systemctl_redis(ssh.base(), "start")
    if not success and output != COMMAND_TIMED_OUT:  # a start that waits for a long load goes on without us
        return False, f"Failed to start Redis: {output}"

    auth = redis_cli_auth()
    question = auth.remote("PING", "DBSIZE")
    clock = asyncio.get_running_loop().time
    deadline = clock() + RESTORE_STEP_TIMEOUT_S
    while True:
        success, output = await ssh.run(question, timeout=_REDIS_CLI_TIMEOUT_S, stdin=auth.stdin)
        if success and "PONG" in output:  # while it loads, Redis answers LOADING instead
            return True, output
        if clock() >= deadline:
            return False, f"Redis not healthy after the start: {output}"
        await asyncio.sleep(_LOADING_POLL_S)


async def _run_on_previous_data(ssh: _SshTarget, files: _RestoreFiles, moved: bool) -> str:
    """Start Redis on the data it had before; says what came of it.

    Called while an error or a cancel is on its way out, so neither ends it early: a try that is cut off is made
    again, and every command may run twice.
    """
    done, outcome, pause = False, "", 0
    for _ in range(_RECOVERY_TRIES):
        try:
            await asyncio.sleep(pause)
            pause = _RECOVERY_PAUSE_S
            done, outcome = await _try_previous_data(ssh, files, moved)
            if done:
                break
        except asyncio.CancelledError:  # the caller re-raises the cancel it has, or is about to end anyway
            pause = 0  # the server may be stopping: no time to lose
            outcome = outcome or "Starting Redis again was interrupted: check it on the node"
        except Exception:
            logger.exception("Could not bring Redis back after a failed restore")
            outcome = "Starting Redis again failed: check it on the node"
    if done:  # only now: while it lies there it tells another try that the data file was never replaced
        await _remove_own_copy(ssh, files.staged)
    return outcome


async def _try_previous_data(ssh: _SshTarget, files: _RestoreFiles, moved: bool) -> Tuple[bool, str]:
    """One try of :func:`_run_on_previous_data`."""
    output = ""
    if moved:  # Redis may run on the restored file by now, and would write it over the previous one
        ok, _ = await systemctl_redis(ssh.base(), "stop")
        if ok:
            ok, output = await ssh.run(_put_back_command(files))
        if not ok:
            return False, (
                "The data Redis had before could not be put back, so Redis was not started on it: check the node. "
                f"That data is in {files.previous} or, if that file does not exist, still in {files.data_file}"
            )
    ok, status = await _start_and_verify_redis(ssh)
    if not ok:
        return False, f"Redis was started again on the data it had before, but does not answer: {status.strip()}"
    aside = f". The restored file is kept on the node as {files.rejected}" if "set-aside" in output.split() else ""
    return True, f"Redis runs again on the data it had before{aside}"


def _put_back_command(files: _RestoreFiles) -> str:
    """Set the restored file aside, if it took the data file's place, and give the previous one its name back.

    Run a second time it changes nothing: by then the rejected file exists and the previous name does not.
    ``-ef``: the swap ended between its two halves, so both names are one file and only the second name goes.
    """
    data_file, previous = shlex.quote(files.data_file), shlex.quote(files.previous)
    staged, rejected = shlex.quote(files.staged), shlex.quote(files.rejected)
    return (  # "sudo true" first: a sudo that fails would answer every question below with "no"
        f"sudo true && if ! sudo test -e {staged} && ! sudo test -e {rejected} && sudo test -e {data_file}; "
        f"then sudo mv -n -T -- {data_file} {rejected}; fi && "
        f"if sudo test {data_file} -ef {previous}; then sudo rm -f -- {previous}; "
        f"elif sudo test -e {previous}; then sudo mv -f -T -- {previous} {data_file}; fi && "
        f"if sudo test -e {rejected}; then echo set-aside; fi"
    )
