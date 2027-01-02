# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every script and playbook takes a Redis dump the same way, and a save that fails ends the step (#24401).

``_shared/files/redis_dump.sh`` is run here for real, by itself and through the step of each caller, with stand-ins
for ``redis-cli``, ``docker``, ``ssh`` and ``scp``. No host and no Redis are involved. The data migration's import is
guarded in ``redis_migration_import_24401_test.py``.
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import stat
import subprocess
from pathlib import Path

import jinja2
import pytest
from repo_tests._ansible_tasks import load_tasks, named
from repo_tests._redis_dump_harness import (
    _ACCESS_BACKUP,
    _ANSIBLE,
    _BASH,
    _FAILURES,
    _MIGRATION,
    _NOT_A_SNAPSHOT,
    _SAVE_FAILS,
    _SCRIPT,
    _SH,
    _TAKES_TOO_LONG,
    _WORKS,
    _dump,
    _no_unfinished_file,
    _program,
    _run,
)

pytestmark = pytest.mark.skipif(
    _SH is None or _BASH is None or shutil.which("timeout") is None, reason="sh, bash and timeout are required"
)


@pytest.fixture()
def programs(tmp_path) -> Path:
    """A directory of stand-ins that comes first in PATH."""
    directory = tmp_path / "bin"
    directory.mkdir()
    return directory


# --- the script itself -------------------------------------------------------


def test_a_snapshot_that_works_is_kept_and_only_its_owner_reads_it(programs, tmp_path):
    _program(programs, "redis-cli", _WORKS)

    done = _dump(programs, tmp_path / "dump.rdb")

    assert done.returncode == 0, done.stderr
    assert (tmp_path / "dump.rdb").read_bytes() == b"REDIS0011 data"
    assert stat.S_IMODE((tmp_path / "dump.rdb").stat().st_mode) == 0o600


@pytest.mark.parametrize("redis_cli", _FAILURES)
def test_a_failed_save_fails_says_why_and_leaves_no_file(programs, tmp_path, redis_cli):
    _program(programs, "redis-cli", redis_cli)

    done = _dump(programs, tmp_path / "dump.rdb")

    assert done.returncode != 0
    assert "failed: " in done.stderr
    assert not (tmp_path / "dump.rdb").exists()
    assert _no_unfinished_file(tmp_path)


def test_a_file_that_is_there_is_refused_and_not_replaced(programs, tmp_path):
    _program(programs, "redis-cli", _WORKS)
    (tmp_path / "dump.rdb").write_bytes(b"REDIS of an earlier run")

    done = _dump(programs, tmp_path / "dump.rdb")

    assert done.returncode != 0
    assert "not replaced" in done.stderr
    assert (tmp_path / "dump.rdb").read_bytes() == b"REDIS of an earlier run"


def test_a_save_that_takes_too_long_ends_at_the_time_limit(programs, tmp_path):
    _program(programs, "redis-cli", _TAKES_TOO_LONG)

    done = _dump(programs, tmp_path / "dump.rdb", "--timeout=1")

    assert done.returncode != 0
    assert "within 1 seconds" in done.stderr
    assert not (tmp_path / "dump.rdb").exists()


@pytest.mark.parametrize("sent", [signal.SIGHUP, signal.SIGINT, signal.SIGTERM], ids=lambda sent: sent.name)
def test_a_signal_ends_the_script_at_once_and_leaves_no_unfinished_copy(programs, tmp_path, sent):
    _program(programs, "redis-cli", f"echo saving >&2; {_TAKES_TOO_LONG}")
    argv = [str(_SH), str(_SCRIPT), f"--env-file={programs / 'none'}", f"--out={tmp_path / 'dump.rdb'}"]
    env = {"PATH": f"{programs}:{os.environ['PATH']}", "HOME": str(programs)}

    with subprocess.Popen(argv, env=env, stderr=subprocess.PIPE, text=True) as script:  # noqa: S603 - own script
        assert script.stderr.readline() == "saving\n"
        script.send_signal(sent)
        ended = script.wait(timeout=10)

    assert ended == 128 + sent
    assert _no_unfinished_file(tmp_path) and not (tmp_path / "dump.rdb").exists()


def test_without_redis_it_fails_and_says_so(programs, tmp_path):
    done = _run([str(_SH), str(_SCRIPT), f"--out={tmp_path / 'dump.rdb'}"], programs, path=str(programs))

    assert done.returncode != 0
    assert "redis-cli is not installed" in done.stderr


def test_the_password_is_no_argument_and_is_not_printed(programs, tmp_path):
    sample = "only-a-sample"
    env_file = tmp_path / "redis-backup.env"
    env_file.write_text(f"REDISCLI_AUTH={sample}\nREDIS_USERNAME=default\n", encoding="utf-8")
    _program(programs, "redis-cli", f'echo "$REDISCLI_AUTH|$*" > "{tmp_path}/asked"\n{_SAVE_FAILS}')

    done = _run(
        [str(_SH), str(_SCRIPT), "--port=6390", f"--env-file={env_file}", f"--out={tmp_path / 'dump.rdb'}"], programs
    )

    credential, _, arguments = (tmp_path / "asked").read_text(encoding="utf-8").strip().partition("|")
    assert credential == sample
    assert arguments.startswith("-p 6390 --user default --rdb ")
    assert sample not in arguments + done.stdout + done.stderr


@pytest.mark.parametrize(("redis_cli", "ok"), [(_WORKS, True), (_SAVE_FAILS, False)])
def test_to_stdout_only_a_complete_snapshot_is_written(programs, redis_cli, ok):
    _program(programs, "redis-cli", redis_cli)

    done = _run([str(_SH), str(_SCRIPT), f"--env-file={programs / 'none'}", "--out=-"], programs)

    assert (done.returncode == 0) is ok
    assert done.stdout == ("REDIS0011 data" if ok else "")


# --- the playbooks -----------------------------------------------------------


def _render(source: str, **names: object) -> str:
    env = jinja2.Environment(  # noqa: S701 - shell text, not markup; repo-owned source
        autoescape=False, undefined=jinja2.StrictUndefined
    )
    return env.from_string(source).render(**names)


def _script_task(task: dict, programs: Path, **names: object) -> subprocess.CompletedProcess:
    """A ``script:`` task the way Ansible runs it: the shell it names, the file and its arguments."""
    command = _render(task["ansible.builtin.script"]["cmd"], redis_port=6390, **names)
    return _run([str(_SH), "-c", f"{task['args']['executable']} {command}"], programs)


def _node_backup_step(programs: Path, backup_path: Path) -> subprocess.CompletedProcess:
    (play,) = load_tasks(_ANSIBLE / "backup-node-data.yml")
    task = named(named(play["tasks"], "Backup Redis data")["block"], "Take a new Redis snapshot")
    names = {"playbook_dir": _ANSIBLE, "backup_path": backup_path, "redis_backup_env_file": programs / "none"}
    return _script_task(task, programs, **names)


def _access_control_step(programs: Path, project_root: Path) -> subprocess.CompletedProcess:
    block = named(load_tasks(_ACCESS_BACKUP), "Back up Redis on its own host")
    (project_root / "backups" / "redis").mkdir(parents=True, exist_ok=True)
    names = {
        "role_path": _ANSIBLE / "roles" / "access_control",
        "project_root": project_root,
        "backup_timestamp": "1",
        "redis_backup_env_file": programs / "none",
    }
    return _script_task(named(block["block"], "Take a new Redis snapshot"), programs, **names)


def _migration_step(programs: Path, backup_dir: Path) -> subprocess.CompletedProcess:
    # docker exec -i <container> <command...>
    _program(programs, "docker", 'shift 3; exec "$@"')
    play = load_tasks(_MIGRATION)[0]
    task = named(named(play["tasks"], "Export Redis data from Docker")["block"], "Take a new Redis snapshot")
    script = _render(
        task["shell"],
        migration_backup_dir=backup_dir,
        playbook_dir=_ANSIBLE / "playbooks",
        redis_backup_env_file=programs / "none",
    )
    return _run([str(_SH), "-c", script], programs)


_STEPS = {
    "node backup": (_node_backup_step, "dump.rdb"),
    "access control": (_access_control_step, "backups/redis/redis_1.rdb"),
    "data migration": (_migration_step, "redis-dump.rdb"),
}


@pytest.mark.parametrize("caller", _STEPS)
@pytest.mark.parametrize("redis_cli", _FAILURES)
def test_a_failed_save_fails_the_step_of_each_playbook(programs, tmp_path, caller, redis_cli):
    step, name = _STEPS[caller]
    _program(programs, "redis-cli", redis_cli)

    done = step(programs, tmp_path)

    assert done.returncode != 0, done.stdout + done.stderr
    assert not (tmp_path / name).exists()


@pytest.mark.parametrize("caller", _STEPS)
def test_contrast_a_save_that_works_passes_the_step_of_each_playbook(programs, tmp_path, caller):
    step, name = _STEPS[caller]
    _program(programs, "redis-cli", _WORKS)

    done = step(programs, tmp_path)

    assert done.returncode == 0, done.stderr
    assert (tmp_path / name).read_bytes() == b"REDIS0011 data"


def test_no_dump_step_hides_its_failure():
    migration = named(load_tasks(_MIGRATION)[0]["tasks"], "Export Redis data from Docker")
    access = named(load_tasks(_ACCESS_BACKUP), "Back up Redis on its own host")

    for block in (migration, access):
        assert "rescue" not in block
        assert not {"ignore_errors", "failed_when"} & named(block["block"], "Take a new Redis snapshot").keys()


def test_access_control_prunes_only_after_the_new_copy():
    names = [task["name"] for task in named(load_tasks(_ACCESS_BACKUP), "Back up Redis on its own host")["block"]]

    assert names.index("Take a new Redis snapshot") < names.index("Remove expired Redis backups")


# --- utils/backup.sh ---------------------------------------------------------


def _backup_sh_redis(programs: Path, backup_dir: Path) -> subprocess.CompletedProcess:
    """``backup_redis`` of the script, with ``ssh`` running the command on this machine."""
    text = (_ANSIBLE / "utils" / "backup.sh").read_text(encoding="utf-8")
    functions = re.findall(r"^(?:redis_on_node|backup_redis_aof|backup_redis)\(\) \{.*?^\}", text, re.M | re.S)
    assert len(functions) == 3
    _program(programs, "ssh", 'shift; exec sh -c "$*"')
    _program(programs, "scp", "exit 1")
    setup = (
        'set -euo pipefail; log() { echo "$*"; }; LOG_FILE="$1/log"; DATABASE_HOST=node; AUTOBOT_REDIS_PORT=6390\n'
        f'REDIS_DUMP_SCRIPT="{_SCRIPT}"\n'
    )
    program = setup + "\n".join(functions) + '\nbackup_redis "$1"\n'
    return _run([str(_BASH), "-c", program, "backup", str(backup_dir)], programs)


@pytest.mark.parametrize(("redis_cli", "ok"), [(_WORKS, True), (_SAVE_FAILS, False), (_NOT_A_SNAPSHOT, False)])
def test_backup_sh_has_a_dump_file_only_after_a_save_that_worked(programs, tmp_path, redis_cli, ok):
    _program(programs, "redis-cli", redis_cli)

    done = _backup_sh_redis(programs, tmp_path)

    assert (done.returncode == 0) is ok, done.stdout + done.stderr
    assert (tmp_path / "redis-dump.rdb").exists() is ok
    assert _no_unfinished_file(tmp_path)
    if ok:
        assert stat.S_IMODE((tmp_path / "redis-dump.rdb").stat().st_mode) == 0o600
