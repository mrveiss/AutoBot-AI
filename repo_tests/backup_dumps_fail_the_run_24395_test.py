# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A dump that fails ends the run that made it (#24395).

``pg_dumpall | gzip`` ends the way ``gzip`` does unless ``pipefail`` is set, and ``gzip`` packs an empty or cut-off
input too. Both places outside the SLM's own code that dump a cluster are run here for real, rendered, with
stand-ins for ``su``: the nightly script of the postgresql role, and the node backup playbook. The playbook's Redis
step is run in ``redis_dump_is_taken_one_way_24401_test.py``.
"""

from __future__ import annotations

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
        names = {path.name for path in backups.iterdir()}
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
    names = {"backup_path": backup_path, "postgres_user": "postgres", **names}
    script = _render(task["ansible.builtin.shell"], **names)
    return _run(script, programs, shell=task.get("args", {}).get("executable", "/bin/sh"))


@pytest.mark.parametrize(("pg_dumpall", "works"), [(_FAILS_AT_ONCE, False), (_STOPS_HALF_WAY, False), (_WORKS, True)])
def test_the_postgresql_step_ends_the_way_the_dump_does(programs, tmp_path, pg_dumpall, works):
    _program(programs, "pg_dumpall", pg_dumpall)

    done = _shell_step("Backup PostgreSQL databases", "Create PostgreSQL backup", programs, tmp_path)

    assert (done.returncode == 0) is works, done.stderr


def test_no_step_of_the_dumps_hides_its_failure():
    for name in ("Backup PostgreSQL databases", "Backup Redis data"):
        block = _block(name)
        assert "rescue" not in block
        for task in [block, *block["block"]]:
            assert not {"ignore_errors", "failed_when"} & task.keys(), task["name"]


@pytest.mark.parametrize(("stack", "plain", "runs"), [(True, False, True), (False, True, True), (False, False, False)])
def test_redis_is_backed_up_wherever_it_keeps_its_data(stack, plain, runs):
    """The redis role uses redis-stack's folder, which the step did not look at."""
    results = [{"stat": {"exists": stack}}, {"stat": {"exists": plain}}]

    assert eval_when(_block("Backup Redis data")["when"], redis_dirs={"results": results}) is runs
