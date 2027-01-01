# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The node of the tests in test_redis_restore_aof_24386.py: ``RedisNode`` with an append-only file (#24386).

On top of the played node of #24367: the live Redis loads its append-only folder and ignores the dump, and a second,
temporary server is played that loads the dump from its folder and writes an append-only folder when told to.
``systemd-run``, ``ps``, ``systemctl show`` and the temporary server's ``redis-cli`` are played; the file commands are
really run.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
from pathlib import Path

from _redis_restore_node import OLD, RedisNode

AOF, NAME = "appendonlydir", "appendonly.aof"
BASE, MANIFEST, MARK = f"{NAME}.1.base.rdb", f"{NAME}.manifest", "mark"
LIVE_MODULES = (
    '[{"name":"search","ver":1,"path":"/opt/redis-stack/lib/redisearch.so","args":["MAXSEARCHRESULTS","10"]},'
    '{"name":"vectorset","ver":1,"path":"","args":[]}]'
)


class AppendOnlyNode(RedisNode):
    """A node whose Redis keeps an append-only file."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.appendonly, self.configured = "yes", ("yes", "dump.rdb")
        self.mark = None  # what GET of the restore's mark answers on the live Redis
        self.loaded_from = AOF  # the folder the live Redis writes its changes to
        self.aof = self.directory / AOF
        self._write_aof(OLD)
        self.version_fields = "redis_version:7.2.4\r\nredis_mode:standalone\r\n"
        self.maxmemory, self.policy = 0, "allkeys-lru"
        self.acl_refuses_mark = False
        self.append_dir_is_mount = False
        self.put_back: str | None = None  # "fails": the line is refused; "lies": it succeeds and does nothing
        self.module_settings: dict[str, str] = {}
        self.append_dir_name = AOF
        self.modules = LIVE_MODULES
        self.temporary: dict | None = None  # the temporary server, while it runs
        self.commands: list[str] = []
        self.inputs: list[bytes] = []
        self.available_kb: int | None = None  # MemAvailable and the free disk, when they are not the real ones
        self.free_kb: int | None = None
        self.fault: str | None = None  # what goes wrong while the append-only data is made
        self.aof_swap_fails = False  # the swap ends after it moved the old folder and before the made one moved in
        self.live_aof_status = "ok"

    # --- the live Redis ------------------------------------------------------

    def _write_aof(self, content: bytes) -> None:
        self.aof.mkdir(exist_ok=True)
        (self.aof / BASE).write_bytes(content)

    def _load(self) -> None:
        super()._load()
        if self.appendonly == "yes":
            self.loaded_from = self.append_dir_name
            base, mark = self.directory / self.loaded_from / BASE, self.directory / self.loaded_from / MARK
            content = base.read_bytes() if base.exists() else b"REDIS"
            self.memory = content if content.startswith(b"REDIS") else None
            self.mark = mark.read_text(encoding="utf-8") if mark.exists() else None
        else:
            self.mark = None

    async def systemctl(self, base: list, action: str, timeout: int = 0):
        folder = self.directory / self.loaded_from
        if action == "stop" and self.memory is not None and self.appendonly == "yes" and folder.is_dir():
            await asyncio.to_thread((folder / BASE).write_bytes, self.memory)  # the append-only file holds every change
        return await super().systemctl(base, action, timeout)

    # --- the temporary server ------------------------------------------------

    def _start_temporary(self, command: str):
        if self.fault == "no start":
            return False, "Failed to start transient service unit"
        words = shlex.split(command)
        # a redis-server given a configuration file that loads modules, and the modules again, ends at once
        if not words[words.index("--", 3) + 2].startswith("--"):
            self.calls.append("build")
            return True, ""
        work = Path(words[words.index("--dir") + 1])
        loaded = (work / "dump.rdb").read_bytes()
        if loaded.startswith(b"REDIS") and self.fault != "ends early":
            self.temporary = {"work": work, "data": loaded, "aof": False, "mark": None}
        self.calls.append("build")
        return True, ""

    async def stop_temporary(self, _base: list, action: str, units: list, **_kwargs):
        assert action == "stop" and units[0].startswith("slm-redis-restore-")
        self.calls.append("end")
        if self.fault != "does not end":
            self.temporary = None

    def _ask_temporary(self, command: str):
        server = self.temporary
        if server is None:
            return False, "Could not connect to Redis"
        if command.endswith("PING"):
            loading = self.fault == "never loads"
            return True, "LOADING Redis is loading the dataset in memory\n" if loading else "PONG\n"
        if command.endswith("INFO keyspace"):
            return True, "# Keyspace\r\ndb0:keys=2,expires=0,avg_ttl=0\r\ndb3:keys=5,expires=1,avg_ttl=9\r\n"
        if " SET " in command and "CONFIG SET" not in command:
            server["mark"] = command.split(" SET ")[1].split()[1]
            return True, "OK\n"
        if "CONFIG SET appendonly yes" in command:
            if self.fault == "refuses config":
                return True, "ERR CONFIG SET failed\n"
            server["aof"] = True
            if self.fault != "no manifest":
                made = server["work"] / AOF
                made.mkdir()
                (made / MANIFEST).write_text("file appendonly.aof.1.base.rdb seq 1 type b\n", encoding="utf-8")
                (made / BASE).write_bytes(server["data"])
                (made / MARK).write_text(server["mark"], encoding="utf-8")
            return True, "OK\n"
        status = "err" if self.fault == "rewrite fails" else "ok"
        return True, (
            f"aof_enabled:{int(server['aof'])}\r\naof_rewrite_in_progress:0\r\naof_rewrite_scheduled:0\r\n"
            f"aof_last_bgrewrite_status:{status}\r\n"
        )

    # --- the shell of the node -----------------------------------------------

    def _facts(self) -> str:
        server = f"{self.version_fields}process_id:4242\r\nexecutable:/opt/redis-stack/bin/redis-server\r\n"
        memory = f"used_memory:1000\r\nmaxmemory:{self.maxmemory}\r\nmaxmemory_policy:{self.policy}\r\n"
        return f"# Server\r\n{server}config_file:/etc/redis-stack.conf\r\n# Memory\r\n{memory}"

    def _settings(self) -> str:
        named = {"appendfilename": NAME, "databases": "16", "ignore-warnings": "", **self.module_settings}
        if self.append_dir_name:  # Redis 6 knows no such setting
            named["appenddirname"] = self.append_dir_name
        return json.dumps(named) + "\n"

    def _answer_about_live(self, command: str):
        if "MODULE LIST" in command:
            return True, self.modules
        if "CONFIG GET" in command and "--json" in command:
            return True, self._settings()
        if "slm:restore-mark:probe" in command:
            return True, "NOPERM No permissions to access a key\n" if self.acl_refuses_mark else "\n0\n"
        if "slm:restore-mark" in command:
            if " DEL " in command:
                return True, "1\n"
            state = f"aof_enabled:1\r\naof_last_bgrewrite_status:{self.live_aof_status}\r\n"
            return True, f"{self.mark or ''}\n{state}aof_last_write_status:ok\r\n"
        return True, self._facts()

    def _room(self, command: str):
        done, output = self._shell(command)
        if self.available_kb is not None:
            output = re.sub(r"MemAvailable:\s+\d+", f"MemAvailable: {self.available_kb}", output)
        if self.free_kb is not None:
            output = re.sub(r"(\s\d+\s+\d+\s+)\d+(\s+\d+%)", rf"\g<1>{self.free_kb}\g<2>", output)
        return (False, "") if self.fault == "room unknown" else (done, output)

    async def run(self, cmd: list, timeout: int = 0, stdin: bytes | None = None):
        command = cmd[-1]
        self.commands.append(command)
        if stdin:
            self.inputs.append(stdin)
        if "redis-cli" in command and " -s " in command:
            return self._ask_temporary(command)
        if "redis-cli" in command and re.search(
            r"INFO server.*INFO memory|appenddirname|MODULE LIST|slm:restore-mark", command
        ):
            return self._answer_about_live(command)
        if command.startswith("ps -o"):
            return True, f" {os.getuid()}  {os.getgid()}\n"
        if command.startswith("systemctl show"):
            return True, "UMask=0022\n"
        if command.startswith("sudo systemd-run"):
            return self._start_temporary(command)
        if command.startswith("systemctl is-active -- slm-redis-restore"):
            return (True, "active\n") if self.temporary else (False, "inactive\n")
        if self.put_back and "unused-restore" in command and "sudo mv -f -T" in command:
            return self.put_back == "lies", "refused"
        if self.append_dir_is_mount and command.startswith("sudo mountpoint"):
            return True, "mount=0\n"
        if "MemAvailable" in command:
            return self._room(command)
        if self.aof_swap_fails and "sudo mv -f -T" in command and "sudo test -d" in command:
            self.aof_swap_fails = False
            self._shell(command.rsplit(" && sudo mv -T -- ", 1)[0])
            return False, "Connection closed"
        return await super().run(cmd, timeout, stdin)

    # --- what is there -------------------------------------------------------

    def files(self) -> dict[str, bytes]:
        """As the base class says, a folder by the data of its base file."""
        found = {}
        for path in self.directory.iterdir():
            name = re.sub(r"-\d{8}T.*", "", path.name)
            if path.is_dir():
                base = path / BASE
                found[name.replace(AOF, "aof")] = base.read_bytes() if base.exists() else b""
            else:
                found[name.removeprefix("dump.rdb").removeprefix(".") or "data"] = path.read_bytes()
        return found
