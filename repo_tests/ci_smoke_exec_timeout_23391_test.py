# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every docker exec/run/wait/cp, curl and wait loop in the smoke jobs is bounded and fails by name (#23391)."""

from __future__ import annotations

import os
import re
import subprocess  # nosec B404 - runs bash on the repo's own smoke library

import pytest
import yaml
from repo_tests._paths import repo_root

from tools.lint._comment_syntax import strip_trailing_comment

_LIB = repo_root() / ".github" / "smoke" / "lib.sh"
_DOCKER_CALL = re.compile(
    r"\bdocker(?:[ -]compose)?\b[^|;&]*?\s(?:exec|run|wait|cp)\s|\bcompose\s+(?:exec|run|wait|cp)\s"
)


def _sh(tmp_path, script):
    """Source lib.sh with a `docker` on PATH that never returns."""
    docker = tmp_path / "docker"
    docker.write_text("#!/bin/sh\nsleep 30\n", encoding="utf-8")
    docker.chmod(0o755)
    env = dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}")
    env.update(SMOKE_EXEC_TIMEOUT_S="1", SMOKE_EXEC_KILL_AFTER_S="1")
    return subprocess.run(  # nosec B603 B607
        ["bash", "-c", f'. "{_LIB}"; {script}'], env=env, capture_output=True, text=True, timeout=20, check=False
    )


@pytest.mark.parametrize(
    "call, named",
    [
        ("fe_ok http://localhost/x", "autobot-frontend: wget http://localhost/x"),
        ("fe_http http://localhost/x < /dev/null", "autobot-frontend: wget http://localhost/x"),
        ("fe_ctype http://localhost/x", "autobot-frontend: sh http://localhost/x"),
        ("ws_upgrade_status /x", "autobot-slm: curl http://autobot-frontend/x"),
        ("compose_exec autobot-postgres sh -c true", "autobot-postgres: sh"),
    ],
)
def test_a_hung_exec_ends_and_is_named_even_when_the_caller_discards_output(tmp_path, call, named):
    run = _sh(tmp_path, f"{call} >/dev/null 2>&1; true")
    assert f"smoke: docker compose exec {named}" in run.stderr
    assert f"::error::'docker compose exec {named}' did not return within 1s" in run.stderr


def test_the_log_line_never_carries_a_header(tmp_path):
    run = _sh(tmp_path, 'fe_http --header "Authorization: Bearer s3cr3t" http://localhost/x < /dev/null')
    assert "s3cr3t" not in run.stderr and "s3cr3t" not in run.stdout


def test_the_bounds_are_env_backed():
    text = _LIB.read_text(encoding="utf-8")
    assert 'SMOKE_EXEC_TIMEOUT_S="${SMOKE_EXEC_TIMEOUT_S:-60}"' in text
    assert 'SMOKE_EXEC_KILL_AFTER_S="${SMOKE_EXEC_KILL_AFTER_S:-10}"' in text


def _code_lines(path):
    """Comment-free logical lines: a backslash continuation is joined to what follows it."""
    lines = [strip_trailing_comment(line, ("#",), escapes=True) for line in path.read_text("utf-8").splitlines()]
    return re.sub(r"\\\s*\n\s*", " ", "\n".join(lines)).splitlines()


def _smoke_workflows():
    workflows = sorted(repo_root().glob(".github/workflows/*.yml"))
    return [p for p in workflows if ".github/smoke/lib.sh" in p.read_text("utf-8")]


def test_no_smoke_job_calls_docker_exec_run_wait_or_cp_unbounded():
    paths = _smoke_workflows() + [_LIB]
    sites = [(p.name, line.strip()) for p in paths for line in _code_lines(p) if _DOCKER_CALL.search(line)]
    assert any(" cp " in line for _, line in sites), "the matcher sees the co-located `compose cp`"
    unbounded = [s for s in sites if not re.search(r'\bbounded "', s[1])]
    assert not unbounded, unbounded


def test_every_curl_in_the_smoke_jobs_has_a_max_time():
    sites = [(p.name, line) for p in _smoke_workflows() + [_LIB] for line in _code_lines(p)]
    curls = [
        (name, part) for name, line in sites for part in re.split(r"&&|\|\|", line) if re.search(r"\bcurl -", part)
    ]
    assert len(curls) >= 3, curls
    assert all("--max-time" in part for _, part in curls), curls


def _waiting_steps():
    for path in _smoke_workflows():
        for job in yaml.safe_load(path.read_text("utf-8"))["jobs"].values():
            for step in job.get("steps", []):
                if re.search(r"^\s*sleep ", step.get("run", ""), re.MULTILINE):
                    yield f"{path.name}: {step['name']}", step


def test_every_wait_loop_has_its_own_deadline_inside_a_step_timeout():
    """The loop must end and say why before the step is killed, however slow each probe is."""
    steps = dict(_waiting_steps())
    assert len(steps) >= 5, sorted(steps)
    for name, step in steps.items():
        run = step["run"]
        deadlines = [int(n) for n in re.findall(r"deadline=\$\(\(SECONDS \+ (\d+)\)\)", run)]
        bounded_loops = re.findall(r"^\s*while [^\n]*\[ \$SECONDS -lt \$deadline \]", run, re.MULTILINE)
        sleeps = re.findall(r"^\s*sleep ", run, re.MULTILINE)
        assert len(bounded_loops) == len(sleeps) == len(deadlines), name
        assert not re.search(r"^\s*for [^\n]*\bseq\b", run, re.MULTILINE), name
        assert max(deadlines) < step.get("timeout-minutes", 0) * 60, name


def _read_only_check(tmp_path, docker, touch_says=None):
    """Run the hardened step's read-only check against a fake `docker` (and `touch`) on PATH."""
    path = repo_root() / ".github" / "workflows" / "hardened-smoke-test.yml"
    steps = yaml.safe_load(path.read_text("utf-8"))["jobs"]
    run = next(
        s["run"]
        for j in steps.values()
        for s in j.get("steps", [])
        if s.get("name") == "Verify hardened constraints are active"
    )
    section = run[run.index('echo "=== Verify read-only root') : run.index('echo "=== Verify PID limit')]
    fakes = {"docker": docker}
    if touch_says is not None:
        fakes["touch"] = f'echo "touch: {touch_says}" >&2; exit 1' if touch_says else "exit 0"
    for name, body in fakes.items():
        (tmp_path / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (tmp_path / name).chmod(0o755)
    env = dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}", SMOKE_EXEC_TIMEOUT_S="1")
    return subprocess.run(  # nosec B603 B607
        ["bash", "-c", f"set -euo pipefail\n{section}"],
        env=env,
        cwd=repo_root(),
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )


# `docker exec autobot-backend <cmd>`: run <cmd> here, so the script sent into the container really executes.
_EXEC_HERE = 'shift 2; exec "$@"'


def test_the_read_only_check_passes_on_erofs(tmp_path):
    run = _read_only_check(tmp_path, _EXEC_HERE, "cannot touch '/readonly-test': Read-only file system")
    assert run.returncode == 0 and "OK backend root filesystem is read-only" in run.stdout


@pytest.mark.parametrize(
    "docker, touch_says",
    [
        (_EXEC_HERE, ""),  # the write succeeded
        (_EXEC_HERE, "cannot touch '/readonly-test': Permission denied"),
        ("echo 'Error: No such container: autobot-backend' >&2; exit 1", None),
        ("echo 'container is restarting' >&2; exit 126", None),
        ("sleep 30", None),
    ],
)
def test_the_read_only_check_fails_without_positive_evidence(tmp_path, docker, touch_says):
    run = _read_only_check(tmp_path, docker, touch_says)
    assert run.returncode != 0 and "OK backend root" not in run.stdout, run.stdout
