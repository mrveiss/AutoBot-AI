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

A Redis that keeps an append-only file loads that and not the data file, so for it the append-only data is made from
the backup before the stop (redis_restore_aof.py), and its folder is exchanged along with the data file (#24386).

The data Redis had stays on the node under ``<data file>.before-restore-<token>`` (the append-only folder under the
same ending) after a restore that worked. Nothing here or elsewhere in the SLM removes it: the operator does.

Others can start Redis while it is meant to be off: a person, a playbook, the SLM's own restart
of failed services, or systemd, for a unit that wants Redis. They can't be kept away, so after
each exchange of the data file the unit is asked whether it is still off.

The answer to the operator is put together in one place, :class:`_Outcome`, from what was asked
on the node. What nobody could ask is said to be unknown.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import re
import shlex
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Tuple

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_ssh import effective_ssh_port, effective_ssh_user
from services.backup_checksum import backup_file_checksum
from services.backup_file import BACKUP_NOT_ON_SERVER, BACKUP_UNREADABLE, file_on_server
from services.backup_jobs import RestoreDone
from services.backup_ssh import COMMAND_TIMED_OUT, run_command, scp_upload_command, ssh_base_command, systemctl_redis
from services.redis_cli_auth import config_get_values, redis_cli_auth
from services.redis_restore_aof import AppendOnlyPlan, build_append_only, read_append_only_plan, restored_mark_problem
from services.redis_restore_files import (
    RestoreFiles,
    files_in_listing,
    keep_command,
    put_back_command,
    stage_command,
    start_guard_command,
    swap_command,
    what_is_left,
)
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

#: What is known about Redis's unit. A start or a stop that is under way counts as running.
_RUNNING, _STOPPED, _UNKNOWN = "running", "stopped", "unknown"
_UNIT_STATES = {"active": _RUNNING, "inactive": _STOPPED, "failed": _STOPPED}
_UNIT_STATES |= dict.fromkeys(("activating", "reloading", "refreshing", "deactivating"), _RUNNING)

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


async def restore_redis_backup(backup: "Backup", node: "Node", storage_dir: Path) -> Tuple[bool, str]:
    """Replace the data of *node*'s Redis with *backup*; (success, what happened).

    The caller has checked that the entry is a completed Redis backup, and holds the node (``start_restore``).
    """
    with contextlib.ExitStack() as agreed:
        try:
            ssh = _SshTarget(node.ip_address, effective_ssh_user(node.ssh_user), effective_ssh_port(node.ssh_port))
            checksum, note = await _checked_backup_file(backup, storage_dir)
            files, plan = await _files_of_running_redis(ssh)
            await _stage(ssh, files, backup.backup_path, checksum)
            held = await _make_append_only(ssh, files, plan, backup.backup_path) if plan else ""
            files = await _ready_to_stop(ssh, files, agreed)
        except _RestoreRefused as refusal:
            return False, f"{refusal}. Redis was not stopped and its data is unchanged"
        except Exception:
            logger.exception("Restore of backup %s failed before Redis was stopped", backup.backup_id)
            return False, "Restore operation failed. Redis was not stopped and its data is unchanged"
        try:
            success, message = await _switch_over(ssh, files)
        except RestoreDone as done:  # a success that ends in a cancel says the same remarks
            done.args = (f"{done}{held}{note}",)
            raise
        return success, f"{message}{held if success else ''}{note}"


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


async def _where_redis_keeps_data(ssh: _SshTarget, *more: str) -> Tuple[str, str, list[str]]:
    """(data file, "yes" or "no" for the append-only file, the lines of the answer, with that to *more* commands).

    What Redis did not say is empty.
    """
    names = ("dir", "dbfilename", "appendonly")
    ok, output = await _ask_redis(ssh, *(f"CONFIG GET {name}" for name in names), *more)
    values = config_get_values(output, *names) if ok else {}
    directory, file_name = values.get("dir", ""), values.get("dbfilename", "")
    said = PurePosixPath(directory).is_absolute() and file_name and "/" not in file_name
    data_file = str(PurePosixPath(directory) / file_name) if said else ""
    return data_file, values.get("appendonly", ""), [line.strip() for line in output.splitlines()]


async def _files_of_running_redis(ssh: _SshTarget) -> Tuple[RestoreFiles, AppendOnlyPlan | None]:
    """Ask Redis where it keeps its data; refuses when it does not say, or would not keep what a dump holds.

    The plan is there when Redis keeps an append-only file.
    """
    data_file, appendonly, lines = await _where_redis_keeps_data(ssh, "INFO replication")
    if not data_file:
        raise _RestoreRefused("Redis on the node did not say where it keeps its data")
    if appendonly not in ("yes", "no"):
        raise _RestoreRefused("Redis on the node did not say whether it keeps an append-only file")
    if "role:master" not in lines:
        raise _RestoreRefused(
            "Redis on the node is a replica, or did not say that it is none. A replica takes the data of its master "
            "again after a start, so the restore would change nothing: restore on the master"
        )
    token = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:12]}"
    files = RestoreFiles(data_file=data_file, token=token)
    if appendonly == "no":
        return files, None
    plan, reason = await read_append_only_plan(ssh, functools.partial(_ask_redis, ssh), files.directory)
    if plan is None:
        raise _RestoreRefused(f"Redis on the node keeps an append-only file. {reason}")
    return replace(files, append_only=f"{files.directory}/{plan.folder_name}"), plan


async def _make_append_only(ssh: _SshTarget, files: RestoreFiles, plan: AppendOnlyPlan, backup_path: str) -> str:
    """Make the append-only data from the staged backup; a remark for the answer. Leaves no copy behind if not."""
    try:
        keys, reason = await build_append_only(ssh, files, plan, backup_path, RESTORE_STEP_TIMEOUT_S)
        if reason:
            raise _RestoreRefused(f"The append-only data could not be made from the backup. {reason}")
    except BaseException:
        await _remove_own_copy(ssh, files.staged, tree=files.workdir)
        raise
    return f". {keys} keys of the backup were loaded; keys that had expired by then are not counted"


async def _stage(ssh: _SshTarget, files: RestoreFiles, backup_path: str, checksum: str) -> None:
    """Copy the backup beside Redis's data under its own name and compare it there; leaves nothing behind if not."""
    upload_dir = f"{_UPLOAD_PARENT}/slm-restore-{files.token}"
    upload = f"{upload_dir}/upload.rdb"
    try:
        ok, output = await ssh.run(f"mkdir -m 700 -- {shlex.quote(upload_dir)}")
        if ok:
            copy = scp_upload_command(ssh.host, ssh.user, ssh.port, backup_path, upload)
            ok, output = await run_command(copy, timeout=RESTORE_STEP_TIMEOUT_S)
        if ok:
            ok, output = await ssh.run(stage_command(files, upload), timeout=RESTORE_STEP_TIMEOUT_S)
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
        await _remove_own_copy(ssh, upload, directory=upload_dir)


async def _ready_to_stop(ssh: _SshTarget, files: RestoreFiles, agreed: contextlib.ExitStack) -> RestoreFiles:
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
        await _remove_own_copy(ssh, files.staged, tree=files.workdir if files.append_only else None)
        raise
    return replace(files, saved_at=saved_at)


async def _remove_own_copy(ssh: _SshTarget, *paths: str, directory: str | None = None, tree: str | None = None) -> None:
    """Best-effort removal of copies this restore made; the stored backup they came from is untouched."""
    command = f"sudo rm -f -- {' '.join(shlex.quote(path) for path in paths)}"
    if directory:
        command += f"; if test -d {shlex.quote(directory)}; then rmdir -- {shlex.quote(directory)}; fi"
    if tree:  # the working folder, which only this restore wrote into
        command += f" && sudo rm -rf -- {shlex.quote(tree)}"
    try:
        ok, output = await ssh.run(command)
    except Exception as exc:  # the restore's own outcome must not be lost to its cleanup
        ok, output = False, type(exc).__name__
    if not ok:
        logger.warning("Could not remove the restore's copies on the node (%s): %s", ", ".join(paths), output.strip())


# --- from the stop on --------------------------------------------------------


@dataclass(frozen=True)
class _Outcome:
    """What is known once a restore has ended, and the one place that puts it into words."""

    files: RestoreFiles
    left: list[str] | None  # the files of this restore on the node; None: it did not list them
    state: str  # _RUNNING, _STOPPED or _UNKNOWN
    detail: str  # Redis's status, or what went wrong last
    restored: bool = False
    in_place: bool = False  # the data file is the previous one, and was while Redis was off
    exchanged: bool = False  # the files were put back, whether or not Redis was off then
    confirmed: bool = False  # Redis answers, and said that it keeps its data in the data file
    elsewhere: str = ""  # Redis answers, and this is why it does not keep that data (_data_elsewhere)
    folder_unsure: bool = False  # the start guard did not say that the append-only folder is there

    def text(self) -> str:
        if self.restored:
            said = f"Restore completed. Redis status: {self.detail}"
        else:
            said = f"{self._after_the_way_back()}{self._append_only_whereabouts()}"
        return f"{said}{what_is_left(self.files, self.left)}"

    def _after_the_way_back(self) -> str:
        files = self.files
        if self.confirmed:
            return f"Redis runs on the data it had before ({files.as_of})"
        if self.elsewhere:
            return f"Redis runs, but {self.elsewhere}. That data is in {self._kept_in()} ({files.as_of})"
        if self.in_place:
            redis = {
                _RUNNING: "Redis is running, but did not confirm that it serves the data it had before",
                _STOPPED: "Redis is stopped",
                _UNKNOWN: "Redis may be stopped: the node did not say whether it runs",
            }[self.state]
            return (
                f"{redis} ({self.detail}). That data was in its place in {files.data_file} when Redis was to be "
                f"started ({files.as_of})"
            )
        if self.exchanged:
            redis = {
                _RUNNING: "Redis is running",
                _STOPPED: "Redis is stopped",
                _UNKNOWN: "The node did not say whether Redis runs",
            }[self.state]
            return (
                f"The data Redis had before was put back in its place in {files.data_file}, but Redis may have run "
                f"meanwhile ({self.detail}), on other data such as the restored one, and may have written that over "
                f"the file. {redis}. The data it had before is in {self._kept_in()} ({files.as_of})"
            )
        redis = {
            _RUNNING: "Redis is running and may be serving the restored data",
            _STOPPED: "Redis is stopped",
            _UNKNOWN: "The node did not say whether Redis runs: if it does, it may be serving the restored data",
        }[self.state]
        return (
            f"The data Redis had before could not be put back ({self.detail}). {redis}. That data is in "
            f"{files.previous} or, if that file does not exist, still in {files.data_file} ({files.as_of})"
        )

    def _append_only_whereabouts(self) -> str:
        """Where the previous append-only files are, unless Redis is known to run on them or there are none."""
        files = self.files
        if not files.append_only or self.confirmed:
            return ""
        if (self.in_place or self.exchanged) and not self.folder_unsure:
            return f". Its append-only files were in their place in {files.append_only}"
        unsure = ". The SLM could not confirm that the append-only folder is in its place" if self.folder_unsure else ""
        return (
            f"{unsure}. Do not start Redis before its append-only files are back: if {files.append_only_previous} "
            f"exists, move {files.append_only} aside if it is there, then rename {files.append_only_previous} to "
            f"{files.append_only}. With that folder missing, Redis starts on a new, empty one"
        )

    def _kept_in(self) -> str:
        """Where the previous data is beyond the reach of Redis, as far as the node listed it."""
        files = self.files
        if self.left is None:
            return f"{files.previous} or, if that file does not exist, in {files.data_file}"
        return files.previous if files.previous in self.left else f"{files.data_file} only"


async def _switch_over(ssh: _SshTarget, files: RestoreFiles) -> Tuple[bool, str]:
    """Stop Redis, give it the staged file, start it; on any failure run it on its previous data again."""
    moved = False
    try:
        await _stop_redis_for_restore(ssh)
        moved = True  # before the command: one that is cut off here may still be carried out on the node
        ok, output = await ssh.run(swap_command(files))
        if not ok:
            raise _StepFailed(f"Failed to move backup file: {output.strip()}")
        await _require_redis_off(ssh)  # one that someone started may have loaded its old data before the swap
        ok, status = await _start_and_verify_redis(ssh)
        if not ok:
            raise _StepFailed(status)
        elsewhere = await _data_elsewhere(ssh, files, "restored data")
        if not elsewhere and files.append_only:
            elsewhere = await restored_mark_problem(functools.partial(_ask_redis, ssh), files.token)
        if elsewhere:
            raise _StepFailed(f"Redis was started, but {elsewhere}")
    except BaseException as exc:
        if not isinstance(exc, (_StepFailed, asyncio.CancelledError)):
            logger.exception("Restore failed after Redis was asked to stop")
        outcome = (await _run_on_previous_data(ssh, files, moved)).text()
        reason = str(exc) if isinstance(exc, _StepFailed) else "The restore was interrupted"
        logger.error("Restore failed: %s. %s", reason, outcome)
        if not isinstance(exc, Exception):
            exc.args = (f"{reason}. {outcome}",)  # #24387: the job records it before it ends
            raise
        return False, f"{reason}. {outcome}"
    logger.info("Restore completed on %s", ssh.host)  # before the cleanup: the runbook takes its absence for unfinished
    done = _Outcome(files, files.kept, _RUNNING, status.strip(), restored=True).text()
    if files.append_only:  # after the try: a cancel here no longer undoes a restore that was verified
        try:
            await _remove_own_copy(ssh, tree=files.workdir)
        except asyncio.CancelledError as cancelled:
            raise RestoreDone(done) from cancelled
    return True, done


async def _stop_redis_for_restore(ssh: _SshTarget) -> None:
    """Stop Redis on the target node; raise if it will not stop (#665, #16060)."""
    logger.info("Stopping %s on %s for restore", REDIS_UNIT, ssh.host)
    ok, out = await systemctl_redis(ssh.base(), "stop", timeout=RESTORE_STEP_TIMEOUT_S)
    if not ok:  # #16060: discarded before -- see services/role_units.py
        raise _StepFailed(f"cannot restore: stop {REDIS_UNIT} on {ssh.host}: {out.strip()}")


async def _unit_state(ssh: _SshTarget) -> str:
    """``_RUNNING``, ``_STOPPED``, or ``_UNKNOWN`` when the node gave no answer that says it."""
    _, output = await ssh.run(f"systemctl is-active -- {shlex.quote(REDIS_UNIT)}")  # an error exit for "inactive"
    return _UNIT_STATES.get(output.split()[-1] if output.split() else "", _UNKNOWN)


async def _require_redis_off(ssh: _SshTarget) -> None:
    """Raise unless the node says that Redis is off."""
    state = await _unit_state(ssh)
    if state == _RUNNING:
        raise _StepFailed("Something else started Redis during the restore")
    if state != _STOPPED:
        raise _StepFailed("The node did not say whether Redis stayed off during the restore")


async def _redis_answers(ssh: _SshTarget) -> Tuple[bool, str]:
    """(whether Redis serves its data; what it said). While it loads, Redis answers LOADING instead of PONG."""
    ok, output = await _ask_redis(ssh, "PING", "DBSIZE")
    return ok and "PONG" in output, output


async def _start_and_verify_redis(ssh: _SshTarget) -> Tuple[bool, str]:
    """Start Redis and wait until it has loaded its data; (success, status output)."""
    logger.info("Starting Redis on %s", ssh.host)
    success, output = await systemctl_redis(ssh.base(), "start")
    if not success and output != COMMAND_TIMED_OUT:  # a start that waits for a long load goes on without us
        return False, f"Failed to start Redis: {output}"

    clock = asyncio.get_running_loop().time
    deadline = clock() + RESTORE_STEP_TIMEOUT_S
    while True:
        answers, output = await _redis_answers(ssh)
        if answers:
            return True, output
        if clock() >= deadline:
            return False, f"Redis not healthy after the start: {output}"
        await asyncio.sleep(_LOADING_POLL_S)


async def _data_elsewhere(ssh: _SshTarget, files: RestoreFiles, data: str) -> str:
    """Why a started Redis does not keep the *data* of the data file, to follow "but"; empty when it does.

    What was changed while Redis ran and not written to its configuration is gone after a start, and so is a promotion
    of a replica to a master.
    """
    data_file, appendonly, lines = await _where_redis_keeps_data(ssh, "INFO replication")
    if not data_file or not appendonly or not any(line.startswith("role:") for line in lines):
        raise _StepFailed("Redis did not say after its start where it keeps its data, or whether it is a replica")
    if files.append_only and appendonly != "yes":
        return f"it did not load the {data} from its append-only files: since its start it keeps none"
    if not files.append_only and appendonly != "no":
        return (
            f"it did not load the {data}: since its start it uses an append-only file, and its next save may replace "
            f"{files.data_file}"
        )
    if data_file != files.data_file:
        return f"it did not load the {data}: since its start it keeps its data in {data_file}"
    if "role:master" not in lines:
        return (
            f"it gives up the {data}: since its start it is a replica and takes the data of its master, which then "
            f"replaces {files.data_file} too"
        )
    return ""


async def _run_on_previous_data(ssh: _SshTarget, files: RestoreFiles, moved: bool) -> _Outcome:
    """Start Redis on the data it had before.

    Called while an error or a cancel is on its way out, so neither ends it early: a try that is cut off is made
    again, and every command may run twice.
    """
    way_back = _WayBack(ssh, files, in_place=not moved)
    pause = 0
    for _ in range(_RECOVERY_TRIES):
        try:
            await asyncio.sleep(pause)
            pause = _RECOVERY_PAUSE_S
            await way_back.attempt()
            break
        except asyncio.CancelledError:  # the caller re-raises the cancel it has, or is about to end anyway
            pause = 0  # the server may be stopping: no time to lose
            way_back.trouble = way_back.trouble or "starting Redis again was interrupted"
        except _StepFailed as failed:
            way_back.trouble = str(failed).strip()
        except Exception:
            logger.exception("Could not bring Redis back after a failed restore")
            way_back.trouble = "starting Redis again failed; the SLM's log says why"
    return await way_back.outcome()


@dataclass
class _WayBack:
    """Redis on its previous data again. What one try reached, the next does not undo."""

    ssh: _SshTarget
    files: RestoreFiles
    in_place: bool  # the data file is the previous one: from here on Redis is started and asked, not stopped
    exchanged: bool = False  # the same, although Redis may have run at that moment
    confirmed: bool = False
    elsewhere: str = ""
    folder_unsure: bool = False
    trouble: str = ""
    tries: int = field(default=0, init=False)

    async def attempt(self) -> None:
        """One try; returns once Redis answers and has said where its data is from, else raises."""
        self.tries += 1
        if not self.in_place:
            await self._put_back()
        elif self.tries == 1:  # Redis did not confirm its stop; it is started whether or not this works
            await self.ssh.run(keep_command(self.files))
        if self.files.append_only:
            self.folder_unsure = not (await self.ssh.run(start_guard_command(self.files)))[0]
        if self.folder_unsure:
            raise _StepFailed("The append-only folder may not be in its place, so Redis was not started")
        ok, status = await _start_and_verify_redis(self.ssh)
        if not ok and not (await _redis_answers(self.ssh))[0]:  # it may run although the start was refused
            raise _StepFailed(status)
        self.elsewhere = await _data_elsewhere(self.ssh, self.files, "data it had before")
        self.confirmed = not self.elsewhere

    async def _put_back(self) -> None:
        """Stop Redis, which may run on the restored file by now, and undo the swap."""
        ok, output = await systemctl_redis(self.ssh.base(), "stop", timeout=RESTORE_STEP_TIMEOUT_S)
        if not ok:
            raise _StepFailed(f"Redis did not stop: {output}")
        self.exchanged = False  # until this try has done it, should it be cut off
        ok, output = await self.ssh.run(put_back_command(self.files, self.tries))
        self.exchanged = ok
        if not ok:
            raise _StepFailed(f"the files could not be exchanged: {output}")
        await _require_redis_off(self.ssh)
        self.in_place = True

    async def outcome(self) -> _Outcome:
        """Ask the node for what is not known yet. The files that served the way back go once Redis runs."""
        files, state = self.files, _RUNNING
        if self.confirmed:
            tree = files.workdir if files.append_only else None
            await _remove_own_copy(self.ssh, files.staged, files.unused, files.previous, tree=tree)
        elif not self.elsewhere:
            state = await _unit_state(self.ssh)
        ok, listing = await self.ssh.run(f"sudo ls -- {shlex.quote(files.directory)}")
        left = files_in_listing(files, listing) if ok else None
        known = {
            "in_place": self.in_place,
            "exchanged": self.exchanged,
            "confirmed": self.confirmed,
            "elsewhere": self.elsewhere,
            "folder_unsure": self.folder_unsure,
        }
        return _Outcome(files, left, state, self.trouble, **known)
