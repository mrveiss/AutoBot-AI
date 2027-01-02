# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The nightly backup and the hybrid deployment script use the one dump too, and claim nothing they did not do (#24401).

Both are run here with stand-ins: the rendered nightly script through its harness, the functions of
``deploy-hybrid.sh`` taken from the file.
"""

from __future__ import annotations

import os
import re

import pytest
from repo_tests._ansible_tasks import load_tasks
from repo_tests._redis_backup_harness import _RUNNABLE, _archives, _retarget, _stage, render
from repo_tests._redis_dump_harness import (
    _ANSIBLE,
    _BASH,
    _SAVE_FAILS,
    _SH,
    _WORKS,
    _program,
    _run,
)

pytestmark = pytest.mark.skipif(_BASH is None or _SH is None, reason="sh and bash are required")

_HYBRID = _ANSIBLE / "deploy-hybrid.sh"


@_RUNNABLE
def test_a_failed_nightly_dump_keeps_the_older_archives_and_adds_none(tmp_path):
    data_dir, backup_dir, bin_dir = _stage(tmp_path, aof="appendonlydir", snapshot="noauth")
    older = backup_dir / "redis-backup-20260101_020000.tar.gz"
    older.write_bytes(b"of an earlier night")
    script = tmp_path / "redis-backup.sh"
    script.write_text(_retarget(render(), backup_dir, data_dir), encoding="utf-8")

    done = _run([str(_BASH), str(script)], bin_dir, path=f"{bin_dir}:{os.environ['PATH']}")

    assert done.returncode != 0
    assert "FAILED" in done.stderr.splitlines()[-1] + done.stdout.splitlines()[-1]
    assert _archives(backup_dir) == [older]
    assert older.read_bytes() == b"of an earlier night"


def test_the_dump_script_is_installed_before_the_script_that_runs_it():
    tasks = load_tasks(_ANSIBLE / "roles" / "redis" / "tasks" / "code_only.yml")
    names = [task["name"] for task in tasks]

    first = names.index("Redis | Install the dump script the backup script runs")
    assert first < names.index("Redis | Create backup script")
    assert tasks[first]["ansible.builtin.copy"]["dest"] == "/usr/local/bin/redis_dump.sh"


def _function(name: str) -> str:
    (found,) = re.findall(rf"^{name}\(\) \{{.*?^\}}", _HYBRID.read_text(encoding="utf-8"), re.M | re.S)
    return found


@pytest.mark.parametrize(("redis_cli", "exported"), [(_WORKS, True), (_SAVE_FAILS, False)])
def test_the_hybrid_migration_never_claims_to_have_imported(tmp_path, redis_cli, exported):
    programs = tmp_path / "bin"
    programs.mkdir()
    # docker ps ... names the container; docker exec -i <container> <command...> runs the command
    _program(programs, "docker", 'if [ "$1" = ps ]; then echo autobot-redis; exit 0; fi; shift 3; exec "$@"')
    _program(programs, "redis-cli", redis_cli)
    setup = (
        'set -euo pipefail; export TMPDIR="$1"; log() { echo "$*"; }\n'
        f'SCRIPT_DIR="{_ANSIBLE}"; REDIS_BACKUP_ENV_FILE="$1/none"\n'
    )

    done = _run([str(_BASH), "-c", f"{setup}{_function('migrate_data')}\nmigrate_data\n", "x", str(tmp_path)], programs)

    assert done.returncode == 1, done.stdout + done.stderr
    assert "completed" not in done.stdout
    assert ("data-migration.yml" in done.stdout) is exported
    dumps = [name for name in os.listdir(tmp_path) if (tmp_path / name / "redis-dump.rdb").is_file()]
    assert bool(dumps) is exported


def test_without_a_local_container_there_is_nothing_to_migrate(tmp_path):
    programs = tmp_path / "bin"
    programs.mkdir()
    _program(programs, "docker", "exit 0")  # docker ps lists nothing
    setup = f'set -euo pipefail; log() {{ echo "$*"; }}\nSCRIPT_DIR="{_ANSIBLE}"\n'

    done = _run([str(_BASH), "-c", f"{setup}{_function('migrate_data')}\nmigrate_data\n"], programs)

    assert done.returncode == 0, done.stdout + done.stderr
    assert "nothing to migrate" in done.stdout


def test_a_full_deployment_validates_and_then_ends_with_the_migration_error(tmp_path):
    steps = "check_prerequisites test_connectivity show_deployment_plan deploy_to_vms update_backend_config"
    stubs = "".join(f"{name}() {{ :; }}\n" for name in [*steps.split(), "show_summary", "show_usage", "read"])
    stubs += 'log() { echo "$*"; }; error_exit() { echo "$1"; exit 1; }\n'
    stubs += "validate_deployment() { echo validated; }; migrate_data() { return 1; }\n"
    program = f"set -euo pipefail\nLOG_FILE=x\n{stubs}{_function('main')}\nmain --full\n"

    done = _run([str(_BASH), "-c", program], tmp_path)

    assert done.returncode == 1
    assert "validated" in done.stdout and "NOT migrated" in done.stdout
