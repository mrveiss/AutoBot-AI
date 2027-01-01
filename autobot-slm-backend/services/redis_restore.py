# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Put a stored Redis backup back on its node, or leave the node as it was (#24367).

Everything that can go wrong without Redis noticing happens while it still runs: the stored
file is checked, Redis is asked where its data is, the file is copied next to that data under
a name of its own and compared again, and Redis saves its data. Only then is Redis stopped,
for two renames and a start. From the stop on, whatever fails, raises or is cancelled ends in
the same place: Redis is started again on the data it had, and the answer says whether that
worked.

That data is the save made right before the stop. Redis may save once more when it stops, but
without save rules, or with a full disk, it does not, so nothing here counts on it and every
answer says as of when the data is.

The data Redis had stays on the node under ``<data file>.before-restore-<token>`` after a
restore that worked. Nothing here or elsewhere in the SLM removes it: the operator does.

Others can start Redis while it is meant to be off: a person, a playbook, the SLM's own restart
of failed services, or systemd, for a unit that wants Redis. They can't be kept away, so after
each exchange of the data file the unit is asked whether it is still off.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import re
import shlex
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Tuple

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_ssh import effective_ssh_port, effective_ssh_user
from services.backup_checksum import backup_file_checksum
from services.backup_file import BACKUP_NOT_ON_SERVER, BACKUP_UNREADABLE, file_on_server
from services.backup_ssh import COMMAND_TIMED_OUT, run_command, scp_upload_command, ssh_base_command, systemctl_redis
from services.redis_cli_auth import config_get_values, redis_cli_auth
from services.redis_save import save_redis_data
from services.role_units import REDIS_UNIT
from services.service_restart import ServiceActionRefused, agreed_action

if TYPE_CHECKING:
    from models.database import Backup, Node

logger = get_logger(__name__)

#: Longest time for each long step: the copy, its checksum, Redis stopping (it may save first) and loading its data.
RESTORE_STEP_TIMEOUT_S = env_int_clamped("AUTOBOT_SLM_REDIS_RESTORE_STEP_TIMEOUT_S", 300, min_v=10, max_v=7200)
_SHORT_COMMAND_TIMEOUT_S = 30  # seconds; what every file command on the node has had
_REDIS_CLI_TIMEOUT_S = 15  # seconds; the same value the backup's redis-cli calls use
_LOADING_POLL_S = 3  # seconds between two questions while Redis loads its data
_RECOVERY_TRIES = 3  # a lost connection or a cancel uses one up
_RECOVERY_PAUSE_S = 5  # seconds before the next try
_UPLOAD_PARENT = "/tmp"  # the upload gets a fresh directory of its own (0700) below it

_SHA256_LINE = re.compile(r"^\\?([0-9a-f]{64}) ", re.MULTILINE)


class _RestoreRefused(Exception):
    """A check before the stop said no; the text is for the caller. Redis was not stopped."""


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
    saved_at: str = ""  # when Redis was asked for the save before the stop

    @property
    def staged(self) -> str:
        """The complete copy of the backup, until it takes the data file's place."""
        return f"{self.data_file}.restore-{self.token}"

    @property
    def previous(self) -> str:
        """The data Redis had before."""
        return f"{self.data_file}.before-restore-{self.token}"

    @property
    def as_of(self) -> str:
        """How recent the previous data is."""
        return f"all of it up to {self.saved_at}; later changes only if Redis saved them when it stopped"

    @property
    def unused(self) -> str:
        """The staged copy on the way back, out of reach of a swap that is still to come."""
        return f"{self.data_file}.unused-restore-{self.token}"

    @property
    def returning(self) -> str:
        """A second name of the previous data, until it takes the data file's place."""
        return f"{self.data_file}.returning-{self.token}"

    @property
    def rejected(self) -> str:
        """What lay in the data file's place when the restore was undone: the restored data."""
        return f"{self.data_file}.failed-restore-{self.token}"

    @property
    def upload_dir(self) -> str:
        return f"{_UPLOAD_PARENT}/slm-restore-{self.token}"


async def restore_redis_backup(backup: "Backup", node: "Node", storage_dir: Path) -> Tuple[bool, str]:
    """Replace the data of *node*'s Redis with *backup*; (success, what happened).

    The caller has checked that the entry is a completed Redis backup, and holds the node (``start_restore``).
    """
    with contextlib.ExitStack() as agreed:
        try:
            ssh = _SshTarget(node.ip_address, effective_ssh_user(node.ssh_user), effective_ssh_port(node.ssh_port))
            checksum, note = await _checked_backup_file(backup, storage_dir)
            files = await _files_of_running_redis(ssh)
            await _stage(ssh, files, backup.backup_path, checksum)
            files = await _ready_to_stop(ssh, files, agreed)
        except _RestoreRefused as refusal:
            return False, f"{refusal}. Redis was not stopped and its data is unchanged"
        except Exception:
            logger.exception("Restore of backup %s failed before Redis was stopped", backup.backup_id)
            return False, "Restore operation failed. Redis was not stopped and its data is unchanged"
        success, message = await _switch_over(ssh, files)
        return success, f"{message}{note}"


# --- before the stop ---------------------------------------------------------


async def _checked_backup_file(backup: "Backup", storage_dir: Path) -> Tuple[str, str]:
    """(sha256 of the stored file, a remark for the answer); refuses a file that is not there or not the backup.

    An old entry whose copy to the SLM failed has no file here, see services/backup_file.py.
    """
    path = file_on_server(backup, storage_dir)
    if path is None:
        raise _RestoreRefused(BACKUP_NOT_ON_SERVER)
    checksum = await backup_file_checksum(path)
    if checksum is None:
        raise _RestoreRefused(BACKUP_UNREADABLE)
    if not backup.checksum:
        return checksum, ". This backup has no stored checksum, so nothing tells whether its file is unchanged"
    if checksum != backup.checksum:
        raise _RestoreRefused("The file of this backup has changed since it was made (checksum mismatch)")
    return checksum, ""


async def _ask_redis(ssh: _SshTarget, *commands: str) -> Tuple[bool, str]:
    """Run Redis *commands* on the node; (success, output)."""
    auth = redis_cli_auth()
    return await ssh.run(auth.remote(*commands), timeout=_REDIS_CLI_TIMEOUT_S, stdin=auth.stdin)


async def _files_of_running_redis(ssh: _SshTarget) -> _RestoreFiles:
    """Ask Redis where it keeps its data; refuses when it does not say, or would not keep what a dump holds."""
    names = ("dir", "dbfilename", "appendonly")
    ok, output = await _ask_redis(ssh, *(f"CONFIG GET {name}" for name in names), "INFO replication")
    values = config_get_values(output, *names) if ok else {}
    directory, file_name = values.get("dir", ""), values.get("dbfilename", "")
    if not PurePosixPath(directory).is_absolute() or not file_name or "/" in file_name:
        raise _RestoreRefused("Redis on the node did not say where it keeps its data")
    if values.get("appendonly") != "no":
        raise _RestoreRefused(
            "Redis on the node keeps an append-only file. At a start it loads that file and not the restored one, "
            "so the restore would change nothing"
        )
    if "role:master" not in (line.strip() for line in output.splitlines()):
        raise _RestoreRefused(
            "Redis on the node is a replica, or did not say that it is none. A replica takes the data of its master "
            "again after a start, so the restore would change nothing: restore on the master"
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


async def _ready_to_stop(ssh: _SshTarget, files: _RestoreFiles, agreed: contextlib.ExitStack) -> _RestoreFiles:
    """Have Redis save, and enter into *agreed* that it may be stopped and started; *files* with the save's time.

    The save comes after the staging: one that worked also shows that the disk has room for both. The stop and every
    start that follows are agreed to as one action, so that none is refused once Redis is off. Leaves no copy behind
    when it refuses.
    """
    try:
        saved_at = f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S} UTC"
        if reason := await save_redis_data(functools.partial(_ask_redis, ssh)):
            raise _RestoreRefused(f"Redis has to save its present data before a restore. {reason}")
        try:
            agreed.enter_context(agreed_action(ssh.host, "restart", [REDIS_UNIT]))
        except ServiceActionRefused as refused:
            raise _RestoreRefused(f"Redis may not be restarted now: {refused.operator_message}") from None
    except BaseException:
        await _remove_own_copy(ssh, files.staged)
        raise
    return replace(files, saved_at=saved_at)


def _stage_command(files: _RestoreFiles, upload: str) -> str:
    """Move the upload into Redis's directory: owner as that directory, mode as the present data file."""
    staged, data_file = shlex.quote(files.staged), shlex.quote(files.data_file)
    directory = shlex.quote(str(PurePosixPath(files.data_file).parent))
    return (
        f"sudo cp -- {shlex.quote(upload)} {staged} && sudo chown --reference={directory} -- {staged} && "
        f"if sudo test -e {data_file}; then sudo chmod --reference={data_file} -- {staged}; "
        f"else sudo chmod 640 -- {staged}; fi"
    )


async def _remove_own_copy(ssh: _SshTarget, *paths: str, directory: str | None = None) -> None:
    """Best-effort removal of copies this restore made; the stored backup they came from is untouched."""
    command = f"sudo rm -f -- {' '.join(shlex.quote(path) for path in paths)}"
    if directory:
        command += f"; if test -d {shlex.quote(directory)}; then rmdir -- {shlex.quote(directory)}; fi"
    try:
        ok, output = await ssh.run(command)
    except Exception as exc:  # the restore's own outcome must not be lost to its cleanup
        ok, output = False, type(exc).__name__
    if not ok:
        logger.warning("Could not remove the restore's copies on the node (%s): %s", ", ".join(paths), output.strip())


# --- from the stop on --------------------------------------------------------


async def _switch_over(ssh: _SshTarget, files: _RestoreFiles) -> Tuple[bool, str]:
    """Stop Redis, give it the staged file, start it; on any failure run it on its previous data again."""
    moved = False
    try:
        await _stop_redis_for_restore(ssh)
        moved = True  # before the command: one that is cut off here may still be carried out on the node
        kept = await _put_in_place(ssh, files)
        if not await _redis_is_off(ssh):  # it may have loaded its old data before the swap
            raise _StepFailed("Something else started Redis during the restore")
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
    remains = f". The data Redis had before is kept on the node as {files.previous} ({files.as_of})" if kept else ""
    return True, f"Restore completed. Redis status: {status.strip()}{remains}"


async def _stop_redis_for_restore(ssh: _SshTarget) -> None:
    """Stop Redis on the target node; raise if it will not stop (#665, #16060)."""
    logger.info("Stopping %s on %s for restore", REDIS_UNIT, ssh.host)
    ok, out = await systemctl_redis(ssh.base(), "stop", timeout=RESTORE_STEP_TIMEOUT_S)
    if not ok:  # #16060: discarded before -- see services/role_units.py
        raise _StepFailed(f"cannot restore: stop {REDIS_UNIT} on {ssh.host}: {out.strip()}")


async def _redis_is_off(ssh: _SshTarget) -> bool:
    """Whether the unit is down; an answer that did not come, and a start that is under way, count as no."""
    _, output = await ssh.run(f"systemctl is-active -- {shlex.quote(REDIS_UNIT)}")
    return output.split()[-1:] in (["inactive"], ["failed"])  # it exits with an error for both


async def _put_in_place(ssh: _SshTarget, files: _RestoreFiles) -> bool:
    """Give the staged file the data file's name; True when Redis had a data file, which is then kept.

    The previous file gets its second name first and the rename replaces it in one step, so there is no moment
    without a data file.
    """
    data_file, previous = shlex.quote(files.data_file), shlex.quote(files.previous)
    ok, output = await ssh.run(  # "sudo true" first: a sudo that fails would answer the question with "no"
        f"sudo true && if sudo test -e {data_file}; then sudo ln -T -- {data_file} {previous} && echo kept; fi && "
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

    clock = asyncio.get_running_loop().time
    deadline = clock() + RESTORE_STEP_TIMEOUT_S
    while True:
        success, output = await _ask_redis(ssh, "PING", "DBSIZE")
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
    way_back = _WayBack(ssh, files, put_back=not moved)
    done, outcome, pause = False, "", 0
    for _ in range(_RECOVERY_TRIES):
        try:
            await asyncio.sleep(pause)
            pause = _RECOVERY_PAUSE_S
            done, outcome = await way_back.attempt()
            if done:
                break
        except asyncio.CancelledError:  # the caller re-raises the cancel it has, or is about to end anyway
            pause = 0  # the server may be stopping: no time to lose
            outcome = outcome or "Starting Redis again was interrupted: check it on the node"
        except Exception:
            logger.exception("Could not bring Redis back after a failed restore")
            outcome = "Starting Redis again failed: check it on the node"
    if done:  # only now: while they lie there they tell another try how far the swap and the way back got
        await _remove_own_copy(ssh, files.staged, files.unused, files.returning, files.previous)
    return outcome


@dataclass
class _WayBack:
    """Redis on its previous data again. What one try reached, the next does not undo."""

    ssh: _SshTarget
    files: _RestoreFiles
    put_back: bool  # the data file is the previous one: from here on Redis is started and asked, not stopped
    aside: str = ""

    async def attempt(self) -> Tuple[bool, str]:
        """One try; (whether Redis runs on that data, what to say)."""
        if not self.put_back and not await self._put_back():
            return False, (
                "The data Redis had before could not be put back, so Redis was not started on it: check the node. "
                f"That data is in {self.files.previous} or, if that file does not exist, still in "
                f"{self.files.data_file} ({self.files.as_of})"
            )
        ok, status = await _start_and_verify_redis(self.ssh)
        if not ok:
            return False, f"Redis was started again on the data it had before, but does not answer: {status.strip()}"
        return True, f"Redis runs again on the data it had before ({self.files.as_of}){self.aside}"

    async def _put_back(self) -> bool:
        """Stop Redis, which may run on the restored file by now, and undo the swap."""
        ok, _ = await systemctl_redis(self.ssh.base(), "stop", timeout=RESTORE_STEP_TIMEOUT_S)
        if not ok:
            return False
        ok, output = await self.ssh.run(_put_back_command(self.files))
        if not ok or not await _redis_is_off(self.ssh):
            return False
        self.put_back = True
        if "set-aside" in output.split():
            self.aside = f". The file that had taken its place is kept on the node as {self.files.rejected}"
        return True


def _put_back_command(files: _RestoreFiles) -> str:
    """Undo the swap as far as it came: set the restored file aside and give the previous one its name back.

    The staged copy is renamed first. A swap that was given up here may still be carried out on the node: it then
    finds nothing to move. If it was faster, this rename fails, and the next try finds the restored file in place.
    The previous file keeps its second name until Redis runs, because a Redis that someone started on the restored
    data writes that over the data file when it is stopped; the next try then puts the previous one back again.
    """
    data_file, previous = shlex.quote(files.data_file), shlex.quote(files.previous)
    staged, unused = shlex.quote(files.staged), shlex.quote(files.unused)
    rejected, returning = shlex.quote(files.rejected), shlex.quote(files.returning)
    return (  # "sudo true" first: a sudo that fails would answer every question below with "no"
        f"sudo true && if sudo test -e {staged}; then sudo mv -f -T -- {staged} {unused}; fi && "
        f"if ! sudo test -e {unused} && ! sudo test -e {rejected} && sudo test -e {data_file}; "
        f"then sudo mv -n -T -- {data_file} {rejected}; fi && "
        f"if sudo test -e {rejected} && sudo test -e {previous} && ! sudo test {data_file} -ef {previous}; "
        f"then sudo rm -f -- {returning} && sudo ln -T -- {previous} {returning} && "
        f"sudo mv -f -T -- {returning} {data_file}; fi && "
        f"if sudo test -e {rejected}; then echo set-aside; fi"
    )
