# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A dump that fails ends the run that made it (#24395).

``pg_dumpall | gzip`` ends the way ``gzip`` does unless ``pipefail`` is set, and ``gzip`` packs an empty or cut-off
input too. Both places outside the SLM's own code that dump a cluster are run here for real, rendered, with
stand-ins for ``su`` and ``redis-cli``: the nightly script of the postgresql role, and the node backup playbook.
"""

from __future__ import annotations

import base64
import gzip
import os
import shutil
import subprocess
from pathlib import Path

import jinja2
import pytest
from repo_tests._ansible_tasks import eval_when, load_tasks, named
from repo_tests._paths import repo_root

_ANSIBLE = repo_root() / "autobot-slm-backend" / "ansible"
_NIGHTLY = _ANSIBLE / "roles" / "postgresql" / "templates" / "autobot-pg-backup.sh.j2"
_NODE_BACKUP = _ANSIBLE / "backup-node-data.yml"
_VERIFY = _ANSIBLE / "verify-backup-restore.yml"
_BASH = shutil.which("bash")

pytestmark = pytest.mark.skipif(_BASH is None, reason="bash is required to run the rendered scripts")

#: What ``pg_dumpall`` does.
_FAILS_AT_ONCE = "echo 'no connection' >&2; exit 1"
_STOPS_HALF_WAY = "echo 'CREATE ROLE one;'; exit 1"
_WORKS = "echo 'CREATE ROLE one;'"


@pytest.fixture()
def programs(tmp_path) -> Path:
    """A directory of stand-ins that comes first in PATH."""
    directory = tmp_path / "bin"
    directory.mkdir()
    _program(directory, "su", 'exec sh -c "$4"')  # su - postgres -c <line>
    _program(directory, "chown", "exit 0")
    return directory


def _program(directory: Path, name: str, text: str) -> None:
    (directory / name).write_text(f"#!/bin/sh\n{text}\n", encoding="utf-8")
    (directory / name).chmod(0o755)


def _render(source: str, **names: object) -> str:
    env = jinja2.Environment(  # noqa: S701 - shell text, not markup; repo-owned source
        autoescape=False, trim_blocks=True, keep_trailing_newline=True, undefined=jinja2.StrictUndefined
    )
    return env.from_string(source).render(**names)


def _run(script: str, programs: Path, shell: str | None = _BASH) -> subprocess.CompletedProcess:
    env = {"PATH": f"{programs}:{os.environ['PATH']}", "HOME": str(programs)}
    return subprocess.run(  # noqa: S603 - fixed argv, repo-owned script
        [str(shell), "-c", script], env=env, capture_output=True, text=True, timeout=60, check=False
    )


# --- the nightly script ------------------------------------------------------


@pytest.fixture()
def nightly(tmp_path, programs):
    """Run the nightly script with a given ``pg_dumpall``; (the run, the names in its directory)."""
    backups = tmp_path / "backups"
    backups.mkdir()
    for name in ("postgresql-all-earlier.sql.gz", "postgresql-all-earlier2.sql.gz.partial"):
        (backups / name).write_bytes(b"of an earlier run")
    script = _render(
        _NIGHTLY.read_text(encoding="utf-8"),
        postgresql_backup_dir=backups,
        postgresql_backup_prefix="postgresql-all",
        postgresql_backup_retention_days=14,
        autobot_user="autobot",
        autobot_group="autobot",
    )

    def _nightly(pg_dumpall: str):
        _program(programs, "pg_dumpall", pg_dumpall)
        done = _run(script, programs)
        names = set(os.listdir(backups))
        earlier = {"postgresql-all-earlier.sql.gz", "postgresql-all-earlier2.sql.gz.partial"}
        assert earlier <= names, "files of earlier runs are not this run's to remove"
        return done, sorted(backups / name for name in names - earlier)

    return _nightly


@pytest.mark.parametrize("pg_dumpall", [_FAILS_AT_ONCE, _STOPS_HALF_WAY])
def test_a_failed_nightly_dump_ends_with_an_error_and_leaves_no_file(nightly, pg_dumpall):
    done, new = nightly(pg_dumpall)

    assert done.returncode != 0
    assert new == []


def test_contrast_a_nightly_dump_that_works_is_kept(nightly):
    done, new = nightly(_WORKS)

    assert done.returncode == 0, done.stderr
    assert [path.suffixes for path in new] == [[".sql", ".gz"]]
    assert gzip.decompress(new[0].read_bytes()) == b"CREATE ROLE one;\n"


# --- the node backup playbook ------------------------------------------------


def _block(name: str) -> dict:
    (play,) = load_tasks(_NODE_BACKUP)
    return named(play["tasks"], name)


def _shell_step(block: str, step: str, programs: Path, backup_path: Path, **names: object):
    """Run one shell step of the playbook the way Ansible would: with the shell it names, sh when it names none."""
    task = named(_block(block)["block"], step)
    names = {"backup_path": backup_path, "postgres_user": "postgres", "redis_port": 6390, **names}
    script = _render(task["ansible.builtin.shell"], **names)
    return _run(script, programs, shell=task.get("args", {}).get("executable", "/bin/sh"))


@pytest.mark.parametrize(("pg_dumpall", "works"), [(_FAILS_AT_ONCE, False), (_STOPS_HALF_WAY, False), (_WORKS, True)])
def test_the_postgresql_step_ends_the_way_the_dump_does(programs, tmp_path, pg_dumpall, works):
    _program(programs, "pg_dumpall", pg_dumpall)

    done = _shell_step("Backup PostgreSQL databases", "Create PostgreSQL backup", programs, tmp_path)

    assert (done.returncode == 0) is works, done.stderr


@pytest.mark.parametrize("exit_code", [0, 1])
def test_the_redis_step_ends_the_way_the_snapshot_does(programs, tmp_path, exit_code):
    _program(programs, "redis-cli", f'echo "$*" > "{tmp_path}/asked"; exit {exit_code}')

    done = _shell_step(
        "Backup Redis data", "Take a new Redis snapshot", programs, tmp_path, redis_backup_env_file=tmp_path / "none"
    )

    assert done.returncode == exit_code, done.stderr
    assert (tmp_path / "asked").read_text(encoding="utf-8").strip() == f"-p 6390 --rdb {tmp_path}/dump.rdb"


def test_the_redis_step_sends_the_credential_of_the_node_and_not_in_its_arguments(programs, tmp_path):
    sample = "only-a-sample"
    env_file = tmp_path / "redis-backup.env"
    env_file.write_text(f"REDISCLI_AUTH={sample}\nREDIS_USERNAME=default\n", encoding="utf-8")
    _program(programs, "redis-cli", f'echo "$REDISCLI_AUTH|$*" > "{tmp_path}/asked"')

    done = _shell_step(
        "Backup Redis data", "Take a new Redis snapshot", programs, tmp_path, redis_backup_env_file=env_file
    )

    assert done.returncode == 0, done.stderr
    credential, _, arguments = (tmp_path / "asked").read_text(encoding="utf-8").strip().partition("|")
    assert credential == sample
    assert arguments == f"-p 6390 --user default --rdb {tmp_path}/dump.rdb"


def test_no_rescue_swallows_a_failed_dump():
    for name in ("Backup PostgreSQL databases", "Backup Redis data"):
        assert "rescue" not in _block(name)


#: Each dump step, the name its result is registered under, and that result when the step failed.
_DUMP_STEPS = [
    ("Backup PostgreSQL databases", "Create PostgreSQL backup", "pg_backup", {"rc": 1}),
    ("Backup Redis data", "Take a new Redis snapshot", "redis_save", {"failed": True}),
    ("Backup Redis data", "Copy the append-only file", "redis_copy", {"failed": True}),
]
_FINAL = "Fail when a database dump is not in this backup"


def _the_run_fails(**results: dict) -> bool:
    """Name the failed parts as the playbook does from *results*, then ask the final task's condition about them."""
    env = jinja2.Environment(autoescape=False, undefined=jinja2.StrictUndefined)  # noqa: S701 - not markup
    env.tests["failed"] = lambda result: bool(result.get("failed"))
    env.filters["intersect"] = lambda left, right: [item for item in left if item in right]
    named_parts = _block("Name the parts that did not succeed")["ansible.builtin.set_fact"]["backup_failed_parts"]
    state = {"transcriber_backup_failed": False, "transcriber_suspect": False}
    state.update({"pg_backup": {"rc": 0}, "config_archives": {}, "tls_archive": {}}, **results)
    parts = env.compile_expression(named_parts.strip().removeprefix("{{").removesuffix("}}"))(**state)
    return env.compile_expression(_block(_FINAL)["when"])(backup_failed_parts=parts)


@pytest.mark.parametrize(("block", "step", "register", "failed"), _DUMP_STEPS)
def test_a_failed_dump_step_fails_the_run(block, step, register, failed):
    assert named(_block(block)["block"], step)["register"] == register

    assert _the_run_fails(**{register: failed}) is True


def test_contrast_the_run_does_not_fail_for_a_dump_when_every_dump_worked():
    assert _the_run_fails() is False
    assert _the_run_fails(tls_archive={"failed": True}) is False


def test_the_final_failure_comes_last_and_is_not_softened():
    (play,) = load_tasks(_NODE_BACKUP)
    order = [task["name"] for task in play["tasks"]]
    for earlier in ("Create manifest file", "Generate checksums for all backup files", "Display backup summary"):
        assert order.index(earlier) < order.index(_FINAL)
    final = _block(_FINAL)
    assert "ansible.builtin.fail" in final
    assert not {"ignore_errors", "failed_when"} & final.keys()


@pytest.mark.parametrize(
    ("recorded", "fails"),
    [
        ("postgresql\n", True),
        ("transcriber, redis files\n", True),
        ("transcriber, tls certificates\n", False),
        (None, False),
    ],
)
def test_a_backup_that_names_a_failed_dump_does_not_pass_the_restore_check(recorded, fails):
    """A dump cut off half way still unpacks and holds a CREATE ROLE line, and a missing one is not looked for."""
    (play,) = load_tasks(_VERIFY)
    steps = named(play["tasks"], "Verify backup restorability")["block"]
    check = named(steps, "Fail a backup that lacks a database dump")
    env = jinja2.Environment(autoescape=False, undefined=jinja2.StrictUndefined)  # noqa: S701 - not markup
    env.filters["b64decode"] = lambda text: base64.b64decode(text).decode("utf-8")
    env.filters["intersect"] = lambda left, right: [item for item in left if item in right]
    read = {} if recorded is None else {"content": base64.b64encode(recorded.encode("utf-8")).decode("ascii")}
    parts = env.compile_expression(check["vars"]["failed_parts"].removeprefix("{{").removesuffix("}}"))

    assert "ansible.builtin.fail" in check
    assert env.compile_expression(check["when"])(failed_parts=parts(incomplete_parts=read)) is fails


@pytest.mark.parametrize(("stack", "plain", "runs"), [(True, False, True), (False, True, True), (False, False, False)])
def test_redis_is_backed_up_wherever_it_keeps_its_data(stack, plain, runs):
    """The redis role uses redis-stack's folder, which the step did not look at."""
    results = [{"stat": {"exists": stack}}, {"stat": {"exists": plain}}]

    assert eval_when(_block("Backup Redis data")["when"], redis_dirs={"results": results}) is runs
