# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every docker exec/run/wait in the smoke jobs is bounded, and a hung one is named (#23391)."""

from __future__ import annotations

import os
import re
import subprocess  # nosec B404 - runs bash on the repo's own smoke library

import pytest
from repo_tests._paths import repo_root

from tools.lint._comment_syntax import strip_trailing_comment

_LIB = repo_root() / ".github" / "smoke" / "lib.sh"
_DOCKER_CALL = re.compile(r"\bdocker(?:[ -]compose)?\b[^|;&]*?\s(?:exec|run|wait)\s|\bcompose\s+(?:exec|run|wait)\s")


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


def test_no_smoke_job_calls_docker_exec_run_or_wait_unbounded():
    workflows = sorted(repo_root().glob(".github/workflows/*.yml"))
    paths = [p for p in workflows if ".github/smoke/lib.sh" in p.read_text("utf-8")] + [_LIB]
    sites = [(p.name, line.strip()) for p in paths for line in _code_lines(p) if _DOCKER_CALL.search(line)]
    assert sites, "the matcher finds the bounded calls, so an empty result means it broke"
    unbounded = [s for s in sites if not re.search(r'\bbounded "', s[1])]
    assert not unbounded, unbounded
