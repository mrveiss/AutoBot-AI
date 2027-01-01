# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The node of the tests in test_redis_restore_24367.py: a directory, and a Redis that is played (#24367).

The file commands the restore sends over SSH are really run there by ``sh``; ``sudo`` is a pass-through that can
refuse. ``systemctl``, ``redis-cli`` and ``scp`` are played. This Redis behaves like the real one where it matters: it
writes its data when it is asked to, and when it is stopped unless it has no save rules; a start reads the
configuration file; and it does not run on a file that is not a dump.
"""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
from pathlib import Path

OLD = b"REDIS old rows"
WRITTEN = b" and one written during the restore"


class RedisNode:
    """The node as the restore reaches it. ``memory`` is the data Redis runs on, None while it is stopped."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.directory = root / "redis's data"  # a name that only a quoted command survives
        self.dump = self.directory / "dump.rdb"
        self.memory: bytes | None = OLD
        self.saves = True  # when it is stopped
        self.can_save = True
        self.last_save, self.clock = 900, 1000
        self.appendonly, self.file_name = "no", "dump.rdb"
        self.configured = ("no", "dump.rdb")  # the same two in the configuration file, which a start reads
        self.role = self.configured_role = "master"  # the same for the role
        self.copied_bytes: int | None = None
        self.stop_results: list[bool] = []  # what the next stops report; True once it is empty
        self.stop_answer_lost = False  # the next stop is carried out and reported as failed
        self.start_results: list[bool] = []  # the same for the starts
        self.unit_answers: list[str | None] = []  # to the next questions whether Redis is off; None: the true one
        # (part of the line at which sudo begins to refuse, for how long: one "call", that "line", or "always")
        self.no_sudo: tuple[str, str] | None = None
        self.no_hard_links = False
        self.swap: str | None = None  # "lost": never ran; "half": ended between its two halves; "late": runs at the
        # next start; "after": runs when the test says so
        self.late_command: str | None = None
        self.started_by_others = 0  # so many times Redis is started again right after a stop, and written to
        self.deaf_answers = 0  # questions after the swap that Redis does not answer
        self.hang_next_start = False
        self.hang_last_cleanup = False
        self.hanging = False
        self.calls: list[str] = []
        self.directory.mkdir()
        self.dump.write_bytes(OLD)
        (root / "bin").mkdir()
        self.refusal = refusal = root / "no-sudo"  # sudo refuses while this file is there; an empty one only once
        (root / "bin" / "sudo").write_text(
            f"#!/bin/sh\nif [ -e {refusal} ]; then [ -s {refusal} ] || rm {refusal}; echo refused >&2; exit 1; fi\n"
            'exec "$@"\n',
            encoding="utf-8",
        )
        (root / "bin" / "sudo").chmod(0o755)

    def _save(self) -> None:
        temp = self.directory / "temp.rdb"  # Redis never writes into the file it has
        temp.write_bytes(self.memory)
        os.replace(temp, self.directory / self.file_name)

    def _load(self) -> None:
        (self.appendonly, self.file_name), self.role = self.configured, self.configured_role
        source = self.directory / self.file_name
        content = source.read_bytes() if source.exists() and self.appendonly == "no" else b"REDIS"
        self.memory = content if content.startswith(b"REDIS") else None

    async def systemctl(self, _base: list, action: str, timeout: int = 0):
        self.calls.append(action)
        if self.refusal.exists():
            return False, "sudo: a password is required"
        if action == "stop":
            if self.stop_results and not self.stop_results.pop(0):
                return False, "Connection refused"
            if self.memory is not None and self.saves:
                self._save()
            self.memory = None
            if self.started_by_others:
                self.started_by_others -= 1
                self._load()
                self.memory += WRITTEN
            if self.stop_answer_lost:
                self.stop_answer_lost = False
                return False, "Connection closed"
        elif self.start_results and not self.start_results.pop(0):
            return False, "sudo: a password is required"
        elif self.memory is None:
            if self.late_command and self.swap != "after":
                command, self.late_command = self.late_command, None
                await asyncio.to_thread(self._shell, command)
            self._load()
            if self.hang_next_start:
                self.hang_next_start, self.hanging = False, True
                await asyncio.Event().wait()
        return True, ""

    def _copy(self, source: str, target: str) -> None:
        Path(target.partition(":")[2]).write_bytes(Path(source).read_bytes()[: self.copied_bytes])

    def _shell(self, command: str):
        if self.no_hard_links and not (self.root / "bin" / "ln").exists():
            (self.root / "bin" / "ln").write_text("#!/bin/sh\necho 'ln: not permitted' >&2; exit 1\n", encoding="utf-8")
            (self.root / "bin" / "ln").chmod(0o755)
        if self.no_sudo and self.no_sudo[0] in command:
            self.refusal.write_text("" if self.no_sudo[1] == "call" else self.no_sudo[1], encoding="utf-8")
            self.no_sudo = None
        try:
            return self._run_line(command)
        finally:
            if self.refusal.exists() and self.refusal.read_text(encoding="utf-8") != "always":
                self.refusal.unlink()

    def _run_line(self, command: str):
        env = {**os.environ, "PATH": f"{self.root / 'bin'}:{os.environ['PATH']}"}
        done = subprocess.run(["sh", "-c", command], env=env, capture_output=True, text=True, check=False)
        return done.returncode == 0, done.stdout + done.stderr

    def _answer_of_redis(self, command: str) -> tuple[bool, str]:
        """What ``redis-cli`` prints for *command*."""
        if self.memory is None:
            return False, "Could not connect to Redis"
        if "CONFIG GET" in command:
            settings = f"dir\n{self.directory}\ndbfilename\n{self.file_name}\nappendonly\n{self.appendonly}\n"
            return True, f"{settings}# Replication\r\nrole:{self.role}\r\n"
        if "BGSAVE" in command:
            self.calls.append("save")
            if self.can_save:
                self._save()
                self.last_save = self.clock
            return True, "Background saving started\n"
        if "INFO persistence" in command:
            self.clock += 1
            saves = f"rdb_bgsave_in_progress:0\r\nrdb_last_save_time:{self.last_save}\r\n"
            return True, f"{self.clock}\n5\n# Server\r\nrun_id:one\r\n# Persistence\r\n{saves}"
        if self.deaf_answers and "stop" in self.calls:
            self.deaf_answers -= 1
            return True, "LOADING Redis is loading the dataset in memory\n"
        return True, "PONG\n3\n"

    async def run(self, cmd: list, timeout: int = 0, stdin: bytes | None = None):
        command = cmd[-1]
        if cmd[0].endswith("scp"):
            self.calls.append("copy")
            self._copy(cmd[-2], command)
            return True, ""
        if "redis-cli" in command:
            return await asyncio.to_thread(self._answer_of_redis, command)
        if command.startswith("systemctl is-active"):
            if self.unit_answers and (answer := self.unit_answers.pop(0)) is not None:
                return False, answer
            return (True, "active\n") if self.memory is not None else (False, "inactive\n")
        if "ln -T" in command and self.swap and self.late_command is None:
            how, self.swap = self.swap, "after" if self.swap == "after" else None
            if how in ("late", "after"):
                self.late_command = command
                return False, "Command timed out"
            if how == "half":
                await asyncio.to_thread(self._shell, command.partition(" && sudo mv")[0])
            return False, "Connection closed"
        if self.hang_last_cleanup and "stop" in self.calls and command.startswith("sudo rm -f"):
            self.hanging = True
            await asyncio.Event().wait()
        return await asyncio.to_thread(self._shell, command)

    def files(self) -> dict[str, bytes]:
        """What lies in Redis's directory: "data", or the part of the name that tells its use (without the token)."""
        found = {}
        for path in self.directory.iterdir():
            use = re.sub(r"-\d{8}T.*", "", path.name.removeprefix("dump.rdb").removeprefix("."))
            found[use or "data"] = path.read_bytes()
        return found

    def set_aside(self) -> dict[str, bytes]:
        """What was in the data file's place when a restore was undone, by path."""
        return {str(path): path.read_bytes() for path in sorted(self.directory.glob("*.failed-restore-*"))}

    def uploads(self) -> list[Path]:
        return list(self.root.glob("slm-restore-*"))
