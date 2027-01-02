# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Stand-ins for the tests of the one way a Redis dump is taken (#24401). Holds no assertion of its own."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from repo_tests._paths import repo_root

_ANSIBLE = repo_root() / "autobot-slm-backend" / "ansible"
_SCRIPT = _ANSIBLE / "_shared" / "files" / "redis_dump.sh"
_MIGRATION = _ANSIBLE / "playbooks" / "data-migration.yml"
_IMPORT = _ANSIBLE / "_shared" / "tasks" / "import_redis_dump.yml"
_ACCESS_BACKUP = _ANSIBLE / "roles" / "access_control" / "tasks" / "backup.yml"
_SH = shutil.which("sh")
_BASH = shutil.which("bash")

#: Only a call with ``--rdb`` is a snapshot, written to the last argument; other questions get no answer.
_LAST = 'case "$*" in *--rdb*) ;; *) exit 0 ;; esac; for last; do :; done; '
_WORKS = _LAST + "printf 'REDIS0011 data' > \"$last\""
#: How redis-cli ends when the save behind the snapshot fails: part of it may be there.
_SAVE_FAILS = _LAST + "printf 'REDIS0011 half' > \"$last\"; echo 'SYNC with master failed' >&2; exit 1"
_NOT_A_SNAPSHOT = _LAST + "echo 'ERR no' > \"$last\""
_TAKES_TOO_LONG = "exec sleep 30"
_FAILURES = [_SAVE_FAILS, _NOT_A_SNAPSHOT]


def _program(directory: Path, name: str, text: str) -> None:
    (directory / name).write_text(f"#!/bin/sh\n{text}\n", encoding="utf-8")
    (directory / name).chmod(0o755)


def _run(argv: list[str], programs: Path, path: str | None = None) -> subprocess.CompletedProcess:
    env = {"PATH": path or f"{programs}:{os.environ['PATH']}", "HOME": str(programs)}
    return subprocess.run(  # noqa: S603 - fixed argv, repo-owned script
        argv, env=env, capture_output=True, text=True, timeout=60, check=False
    )


def _dump(programs: Path, out: Path, *options: str) -> subprocess.CompletedProcess:
    return _run([str(_SH), str(_SCRIPT), f"--env-file={programs / 'none'}", *options, f"--out={out}"], programs)


def _no_unfinished_file(directory: Path) -> bool:
    return not [path for path in directory.iterdir() if ".partial" in path.name]
