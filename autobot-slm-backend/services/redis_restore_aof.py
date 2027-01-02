# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Make a Redis append-only folder from a stored dump, while the node's Redis still runs (#24386).

A Redis with the append-only file on loads that at a start and ignores the dump. So the append-only data is made from
the dump: a second ``redis-server`` runs for as long as that takes, as the service's user, on a unix socket in a folder
of its own beside the data, loads the dump with the append-only file off, and is then told to switch it on, which makes
Redis write the files. The node's own Redis and its configuration are not touched; the switch-over is
redis_restore.py's.

The second server gets no configuration file: one that names modules would load them twice, which ends a
``redis-server``, and it must inherit no replication, cluster, ACL or include setting. It gets the binary, the modules
with their arguments and settings, the database count and the file names the running server reports. So it has no
password; its socket is in a folder only its user (and ``sudo``) can enter, and it listens on no port.

The second server is a transient systemd unit with ``RuntimeMaxSec``, so the node ends it even if the SLM is gone.

A mark is written into it before the files are made. The node's Redis has loaded those files when it has the mark.
"""

from __future__ import annotations

import asyncio
import json
import re
import shlex
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Tuple

from autobot_shared.logging_manager import get_logger
from autobot_shared.secret_redaction import is_credential_field
from autobot_shared.ssot_constants import TTL_24_HOURS
from services.redis_cli_auth import mask_redis_password
from services.redis_restore_files import RestoreFiles
from services.role_units import REDIS_UNIT
from services.service_restart import run_systemctl_over_ssh

logger = get_logger(__name__)

_POLL_S = 2  # seconds between two questions to the temporary server
_CLI_TIMEOUT_S = 15  # seconds; as for every redis-cli call of a restore
_RUNTIME_STEPS = 3  # loading, writing the append-only files, stopping: what the temporary server may live for
_MEMORY_MARGIN = 1.25  # on top of what the dump says its data took in memory
_MEMORY_PER_DUMP_BYTE = 4  # for a dump that does not say it
# How far above maxmemory a dump's used-mem may be where Redis evicts: used-mem is all the allocator held, client and
# persistence buffers included, which Redis partly leaves out when it decides to evict. A full node with allkeys-lru,
# the role's default, therefore records a little more than maxmemory.
_EVICTING_MARGIN = 1.10
_NOEVICTION_MARGIN = 1.0  # nothing is evicted, and every write is refused from the first byte above maxmemory
_DUMP_HEADER_BYTES = 4096
_USED_MEM_FIELD = b"\xfa\x08used-mem"  # the auxiliary field of a dump that holds the memory its data took
_INT_ENCODINGS = {0xC0: 1, 0xC1: 2, 0xC2: 4}

#: Runs the given Redis commands on the node's Redis; (success, output).
AskRedis = Callable[..., Awaitable[Tuple[bool, str]]]


class _CannotBuild(Exception):
    """Why no append-only data can be made; the text is for the caller."""


@dataclass(frozen=True)
class AppendOnlyPlan:
    """What the running Redis and its unit say the temporary server has to be."""

    executable: str
    modules: tuple[tuple[str, tuple[str, ...]], ...]
    settings: tuple[tuple[str, str], ...]  # what modules keep as <module>.<name>, and ignore-warnings
    uid: int
    gid: int
    umask: str
    databases: int
    folder_name: str
    file_name: str
    used_memory: int
    maxmemory: int
    maxmemory_policy: str


def _info_fields(output: str) -> dict[str, str]:
    return dict(line.strip().split(":", 1) for line in output.splitlines() if ":" in line)


def _json_in(output: str, opening: str):
    """The value ``redis-cli --json`` printed, which a message of ``ssh`` may precede; ValueError when there is none."""
    return json.JSONDecoder().raw_decode(output[output.index(opening) :])[0]


def _modules_in(output: str) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """(path, arguments) of each loaded module in the answer of ``--json MODULE LIST``."""
    try:
        named = [(module["path"], tuple(str(arg) for arg in module["args"])) for module in _json_in(output, "[")]
    except (ValueError, KeyError, TypeError):
        raise _CannotBuild("Redis did not say which modules it has loaded, and from which files") from None
    return tuple((path, args) for path, args in named if path)  # one without a file is built into Redis


async def _service_identity(ssh, pid: str) -> Tuple[int, int, str]:
    """(uid, gid, umask) the running Redis has."""
    ok, output = await ssh.run(f"ps -o uid= -o gid= -p {shlex.quote(pid)}")
    ids = re.search(r"^\s*(\d+)\s+(\d+)\s*$", output, re.MULTILINE) if ok else None
    ok, shown = await ssh.run(f"systemctl show -p UMask -- {shlex.quote(REDIS_UNIT)}")
    umask = re.search(r"^UMask=([0-7]+)\s*$", shown, re.MULTILINE) if ok else None
    if ids is None or umask is None:
        raise _CannotBuild("The node did not say as which user Redis runs")
    return int(ids.group(1)), int(ids.group(2)), umask.group(1)


async def _settings(ask: AskRedis) -> dict[str, str]:
    """The running values the temporary server depends on, by name; ``*.*`` are the settings modules registered."""
    names = "appenddirname appendfilename databases ignore-warnings '*.*'"
    ok, output = await ask(f"--json CONFIG GET {names}")
    try:
        return {str(name): str(value) for name, value in _json_in(output if ok else "", "{").items()}
    except (ValueError, AttributeError):
        raise _CannotBuild("Redis did not say how it is set up") from None


def _names_a_credential(name: str) -> bool:
    return is_credential_field(name.replace(".", "_").replace("-", "_"))


def _require_passable(plan: AppendOnlyPlan) -> None:
    """Refuse what a unit's command line would not hand on as it is."""
    module_words = [word for path, args in plan.modules for word in (path, *args)]
    setting_words = [word for setting in plan.settings for word in setting]
    if any("$" in word for word in (*module_words, *setting_words)):
        raise _CannotBuild("A module's path, argument or setting holds a $, which systemd would replace")
    if any(word.startswith("--") for _, args in plan.modules for word in args):
        raise _CannotBuild("A module's argument begins with --, which redis-server would take for a setting of its own")
    names = [name for name, _ in plan.settings]  # one without a value was left out: it holds no secret
    names += [name for _, args in plan.modules for name, value in zip(args, args[1:]) if value]
    if any(_names_a_credential(name) for name in names):
        raise _CannotBuild(
            "A module's setting or argument is named like a credential, and the temporary server's command line can be "
            "read by others on the node"
        )


async def _require_movable(ssh, folder: str) -> None:
    """The live append-only folder has to be a plain folder, which a rename moves with its data."""
    quoted = shlex.quote(folder)
    ok, output = await ssh.run(f"LC_ALL=C sudo stat -c %F -- {quoted}")  # the words below are English
    kind = output.strip().splitlines()[-1] if output.strip() else ""
    if not ok and "No such file" in output:
        raise _CannotBuild(f"Its folder for that, {folder}, is not there")
    if ok and kind == "symbolic link":
        raise _CannotBuild(f"{folder} is a symbolic link: the restore would move the link and not the data")
    if not ok or kind != "directory":
        raise _CannotBuild(f"The node did not say that {folder} is a folder")
    ask = 'mountpoint -q -- "$1"; echo "mount=$?"'  # inside the root shell: a sudo that fails prints nothing
    _, output = await ssh.run(f"sudo sh -c {shlex.quote(ask)} sh {quoted}")
    if "mount=0" in output.split():
        raise _CannotBuild(f"{folder} is a mount point, which can't be renamed")
    if not {"mount=1", "mount=32"} & set(output.split()):  # what mountpoint ends with for "no mount point"
        raise _CannotBuild(f"The node did not say whether {folder} is a mount point")


async def _require_mark_access(ask: AskRedis) -> None:
    """Refuse now, not after the exchange, when the SLM's Redis user may not read and remove the restore's mark."""
    probe = _restore_mark("probe")
    ok, output = await ask(f"GET {probe}", f"DEL {probe}")
    if not ok or "0" not in output.split() or any(word in output for word in ("NOPERM", "NOAUTH", "ERR")):
        raise _CannotBuild("The SLM's Redis user may not read and delete the key the restore checks its result with")


async def _read_plan(ssh, ask: AskRedis, directory: str) -> AppendOnlyPlan:
    ok, output = await ask("INFO server", "INFO memory")
    fields = _info_fields(output)
    if not ok or not fields.get("executable") or not fields.get("process_id", "").isdigit():
        raise _CannotBuild("Redis did not say which program it runs")
    if fields.get("redis_mode") != "standalone":
        raise _CannotBuild("Redis is a cluster node or a sentinel, which this restore can't take care of")
    major = fields.get("redis_version", "").split(".")[0]
    if not major.isdigit() or int(major) < 7:
        raise _CannotBuild(
            "This restore needs Redis 7. Redis before version 7 keeps its append-only data in a single file, which it "
            "does not make: restore by hand"
        )
    if not fields.get("used_memory", "").isdigit() or not fields.get("maxmemory", "").isdigit():
        raise _CannotBuild("Redis did not say how much memory it uses and may use")
    if not fields.get("maxmemory_policy"):
        raise _CannotBuild("Redis did not say what it does when its memory is full")
    values = await _settings(ask)
    folder, file_name = values.get("appenddirname", ""), values.get("appendfilename", "")
    if not folder or not file_name or "/" in folder + file_name or folder in (".", ".."):
        raise _CannotBuild("Redis did not name the folder and file of its append-only data")
    if not values.get("databases", "").isdigit():
        raise _CannotBuild("Redis did not say how many databases it has")
    await _require_movable(ssh, f"{directory}/{folder}")
    await _require_mark_access(ask)
    ok, listed = await ask("--json MODULE LIST")
    modules = _modules_in(listed if ok else "")
    settings = tuple(
        (name, value)
        for name, value in values.items()
        if ("." in name and (value or not _names_a_credential(name))) or (name == "ignore-warnings" and value)
    )
    uid, gid, umask = await _service_identity(ssh, fields["process_id"])
    plan = AppendOnlyPlan(
        executable=fields["executable"],
        modules=modules,
        settings=settings,
        uid=uid,
        gid=gid,
        umask=umask,
        databases=int(values["databases"]),
        folder_name=folder,
        file_name=file_name,
        used_memory=int(fields["used_memory"]),
        maxmemory=int(fields["maxmemory"]),
        maxmemory_policy=fields["maxmemory_policy"],
    )
    _require_passable(plan)
    return plan


async def read_append_only_plan(ssh, ask: AskRedis, directory: str) -> Tuple[AppendOnlyPlan | None, str]:
    """(the plan, ""), or (None, why no append-only data can be made on this node). Changes nothing."""
    try:
        return await _read_plan(ssh, ask, directory), ""
    except _CannotBuild as reason:
        return None, str(reason)


def dump_used_memory(path: str) -> int | None:
    """The bytes of memory the dump at *path* says its data took; None when it does not say."""
    with Path(path).open("rb") as dump:
        head = dump.read(_DUMP_HEADER_BYTES)
    at = head.find(_USED_MEM_FIELD)
    if at < 0:
        return None
    value = head[at + len(_USED_MEM_FIELD) :]
    if not value:
        return None
    if width := _INT_ENCODINGS.get(value[0]):
        return int.from_bytes(value[1 : 1 + width], "little", signed=True)
    text = value[1 : 1 + value[0]] if value[0] < 64 else b""
    return int(text) if text.isdigit() else None


async def _require_room(ssh, files: RestoreFiles, plan: AppendOnlyPlan, backup_path: str) -> None:
    """Refuse unless the disk takes the files, the memory a second copy of the data, and maxmemory the data."""
    ok, output = await ssh.run(
        f"sudo stat -c size=%s -- {shlex.quote(files.staged)} && "
        f"df -Pk -- {shlex.quote(files.directory)} | tail -n 1 && grep MemAvailable /proc/meminfo"
    )
    size = re.search(r"^size=(\d+)\s*$", output, re.MULTILINE)
    free = re.search(r"\s\d+\s+\d+\s+(\d+)\s+\d+%", output)
    memory = re.search(r"^MemAvailable:\s+(\d+) kB", output, re.MULTILINE)
    if not ok or size is None or free is None or memory is None:
        raise _CannotBuild("The node did not say how much disk space and memory are free")
    dump_bytes = int(size.group(1))
    if int(free.group(1)) * 1024 < 2 * dump_bytes:
        raise _CannotBuild(f"The disk of Redis's data has less than {2 * dump_bytes} bytes free")
    said = await asyncio.to_thread(dump_used_memory, backup_path)
    margin = _NOEVICTION_MARGIN if plan.maxmemory_policy == "noeviction" else _EVICTING_MARGIN
    if plan.maxmemory and said and said > plan.maxmemory * margin:
        raise _CannotBuild(
            f"The backup's data took {said} bytes and Redis may use {plan.maxmemory} (maxmemory): after the start it "
            "would evict keys or refuse writes"
        )
    needed = int((said or max(plan.used_memory, _MEMORY_PER_DUMP_BYTE * dump_bytes)) * _MEMORY_MARGIN)
    if int(memory.group(1)) * 1024 < needed:
        raise _CannotBuild(f"The node has less than the {needed} bytes of free memory a second copy of the data needs")


def _server_command(files: RestoreFiles, plan: AppendOnlyPlan, unit: str, lifetime_s: int) -> str:
    """The temporary server, without a configuration file: all it needs is here."""
    work = files.workdir
    args = [plan.executable]
    for path, module_args in plan.modules:
        args += ["--loadmodule", path, *module_args]
    options = {
        "port": "0",
        "protected-mode": "no",  # nothing reaches it but the socket, whatever a version counts as local
        "unixsocket": f"{work}/redis.sock",
        "unixsocketperm": "700",
        "dir": work,
        "dbfilename": files.data_name,
        "appendonly": "no",
        "appenddirname": plan.folder_name,
        "appendfilename": plan.file_name,
        "aof-use-rdb-preamble": "yes",  # what a module keeps outside its keys is only in that form
        "databases": str(plan.databases),
        "save": "",  # it writes no dump: the one in its folder is a second name of the staged backup
        "daemonize": "no",
        "pidfile": f"{work}/redis.pid",
        "logfile": f"{work}/redis.log",
    }
    for name, value in (*options.items(), *plan.settings):
        args += [f"--{name}", value]
    unit_settings = (
        f"User={plan.uid}",
        f"Group={plan.gid}",
        f"UMask={plan.umask}",
        f"RuntimeMaxSec={lifetime_s}",
        "OOMScoreAdjust=1000",  # when memory runs out the node ends this server, not the one in use
    )
    settings = " ".join(f"-p {setting}" for setting in unit_settings)
    return f"sudo systemd-run --quiet --collect --unit={shlex.quote(unit)} {settings} -- {shlex.join(args)}"


@dataclass(frozen=True)
class _Temporary:
    """The temporary server on the node."""

    ssh: object
    files: RestoreFiles
    unit: str
    step_s: int

    async def ask(self, command: str) -> str:
        """Without a credential, as it has none; ``sudo`` because its folder is closed to the SSH user."""
        line = f"sudo redis-cli -s {shlex.quote(f'{self.files.workdir}/redis.sock')} {command}"
        ok, output = await self.ssh.run(line, timeout=_CLI_TIMEOUT_S)
        return output if ok else ""

    async def start(self, plan: AppendOnlyPlan) -> None:
        """Give it a folder with the dump under a second name, and start it there."""
        work = shlex.quote(self.files.workdir)
        dump = shlex.quote(f"{self.files.workdir}/{self.files.data_name}")
        ok, output = await self.ssh.run(
            f"sudo mkdir -m 700 -- {work} && sudo ln -- {shlex.quote(self.files.staged)} {dump} && "
            f"sudo chown {plan.uid}:{plan.gid} -- {work}"
        )
        if ok:
            ok, output = await self.ssh.run(_server_command(self.files, plan, self.unit, _RUNTIME_STEPS * self.step_s))
        if not ok:
            raise _CannotBuild(f"The temporary Redis server could not be started: {output.strip()}")

    async def _stopped(self) -> bool:
        _, output = await self.ssh.run(f"systemctl is-active -- {shlex.quote(self.unit)}")
        return bool(output.split()) and output.split()[-1] in ("inactive", "failed")

    async def _failure(self, what: str) -> _CannotBuild:
        _, output = await self.ssh.run(f"sudo tail -n 3 -- {shlex.quote(self.files.workdir + '/redis.log')}")
        return _CannotBuild(f"{what}. Its log ends: {mask_redis_password(output.strip())}")

    async def wait_until(self, done: Callable[[], Awaitable[bool]], what: str) -> None:
        """Ask *done* until it says yes; raises when the server has ended or the step's time is over."""
        clock = asyncio.get_running_loop().time
        deadline = clock() + self.step_s
        while not await done():
            if await self._stopped():
                raise await self._failure(f"The temporary Redis server ended before it {what}")
            if clock() >= deadline:
                raise await self._failure(f"The temporary Redis server had not {what} after {self.step_s} seconds")
            await asyncio.sleep(_POLL_S)

    async def loaded(self) -> bool:
        return "PONG" in await self.ask("PING")

    async def written(self) -> bool:
        """Whether the append-only files are made; raises when Redis says it could not make them."""
        fields = _info_fields(await self.ask("INFO persistence"))
        if fields.get("aof_last_bgrewrite_status") == "err":
            raise await self._failure("The temporary Redis server could not write the append-only files")
        idle = fields.get("aof_rewrite_in_progress") == "0" and fields.get("aof_rewrite_scheduled") == "0"
        return idle and fields.get("aof_enabled") == "1"

    async def end(self) -> bool:
        """Stop it; whether the node says it is gone. Never raises: the restore's outcome comes first."""
        try:
            await run_systemctl_over_ssh(
                self.ssh.base(),
                "stop",
                [self.unit],
                use_noninteractive_sudo=False,
                timeout=self.step_s or _CLI_TIMEOUT_S,
                merge_stderr=True,
                tolerate_failure=True,
            )
            return await self._stopped()
        except Exception:
            logger.exception("Could not stop the temporary Redis server %s", self.unit)
            return False


def _restore_mark(token: str) -> str:
    return f"slm:restore-mark:{token}"


async def _make_files(server: _Temporary, plan: AppendOnlyPlan) -> int:
    """Load the dump, mark it, have the append-only files written; the number of keys the dump held."""
    await server.wait_until(server.loaded, "loaded the backup")
    keys = sum(int(n) for n in re.findall(r"^db\d+:keys=(\d+)", await server.ask("INFO keyspace"), re.MULTILINE))
    token = server.files.token
    marked = await server.ask(f"SET {_restore_mark(token)} {token} EX {TTL_24_HOURS}")
    switched = await server.ask("CONFIG SET appendonly yes")
    if "OK" not in marked.split() or "OK" not in switched.split():
        raise _CannotBuild("The temporary Redis server did not switch the append-only file on")
    await server.wait_until(server.written, "written the append-only files")
    return keys


async def _check_and_label_files(server: _Temporary, plan: AppendOnlyPlan) -> None:
    """The manifest is there, and the made folder gets the mode of the one it will replace."""
    made = f"{server.files.workdir}/{plan.folder_name}"
    ok, output = await server.ssh.run(
        f"sudo test -s {shlex.quote(f'{made}/{plan.file_name}.manifest')} && "
        f"sudo chmod --reference={shlex.quote(server.files.append_only)} -- {shlex.quote(made)}"
    )
    if not ok:
        raise _CannotBuild(f"The append-only files were not made completely: {output.strip()}")


async def build_append_only(
    ssh, files: RestoreFiles, plan: AppendOnlyPlan, backup_path: str, step_s: int
) -> Tuple[int, str]:
    """(keys in the backup, ""), or (0, why there are no append-only files). The temporary server is ended either way.

    What it leaves in ``files.workdir`` is the caller's to move or remove.
    """
    server = _Temporary(ssh, files, f"slm-redis-restore-{files.token}", step_s)
    try:
        await _require_room(ssh, files, plan, backup_path)
        try:
            await server.start(plan)
            keys = await _make_files(server, plan)
        finally:
            ended = await server.end()
        if not ended:
            raise _CannotBuild("The node did not say that the temporary Redis server has ended")
        await _check_and_label_files(server, plan)
    except _CannotBuild as reason:
        return 0, str(reason)
    return keys, ""


async def restored_mark_problem(ask: AskRedis, token: str) -> str:
    """Why a started Redis did not load the files that were made, to follow "but"; empty when it did.

    The mark is removed once it was seen; one that stays expires by itself.
    """
    ok, output = await ask(f"GET {_restore_mark(token)}", "INFO persistence")
    lines = [line.strip() for line in output.splitlines()]
    if not ok or token not in lines:
        return "it did not load the restored data: the mark of the restored append-only files is not in it"
    for field in ("aof_enabled:1", "aof_last_bgrewrite_status:ok", "aof_last_write_status:ok"):
        if field not in lines:
            return f"it does not keep the restored data in its append-only file as it should (no {field})"
    await ask(f"DEL {_restore_mark(token)}")
    return ""
