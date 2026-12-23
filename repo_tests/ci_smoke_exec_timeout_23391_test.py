# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every docker exec/run/wait/cp, curl and wait loop in the smoke jobs is bounded and fails by name (#23391)."""

from __future__ import annotations

import os
import re
import subprocess  # nosec B404  # runs bash on the repo's own smoke library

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


def _joined(text):
    """A backslash continuation is joined to what follows it."""
    return re.sub(r"[ \t]*\\\s*\n\s*", " ", text)


# A `#` inside a word (`${#arr[@]}`, `$#`, `url#frag`) is not a comment in bash.
_MID_WORD_HASH = re.compile(r"(?<=[^\s;&|()])#")


def _code(line):
    """*line* without its comment; mid-word `#` is masked from the shared stripper, which cuts at any unquoted one."""
    return line[: len(strip_trailing_comment(_MID_WORD_HASH.sub("_", line), ("#",), escapes=True))]


def _code_lines(text):
    """Comment-free logical lines."""
    lines = [_code(line) for line in text.splitlines()]
    return _joined("\n".join(lines)).splitlines()


def _smoke_workflows():
    workflows = sorted(repo_root().glob(".github/workflows/*.yml"))
    return [p for p in workflows if ".github/smoke/lib.sh" in p.read_text("utf-8")]


def _docker_calls(text):
    return [line.strip() for line in _code_lines(text) if _DOCKER_CALL.search(line)]


def _unbounded_docker_calls(text):
    return [call for call in _docker_calls(text) if not re.search(r'\bbounded "', call)]


def _curl_calls(text):
    parts = [part for line in _code_lines(text) for part in re.split(r"&&|\|\|", line)]
    return [part.strip() for part in parts if re.search(r"\bcurl -", part)]


def _curls_without_max_time(text):
    return [call for call in _curl_calls(text) if "--max-time" not in call]


def _smoke_sources():
    return [(p.name, p.read_text(encoding="utf-8")) for p in _smoke_workflows() + [_LIB]]


def test_no_smoke_job_calls_docker_exec_run_wait_or_cp_unbounded():
    sources = _smoke_sources()
    calls = [call for _, text in sources for call in _docker_calls(text)]
    assert any(" cp " in call for call in calls), "the matcher sees the co-located `compose cp`"
    unbounded = [(name, call) for name, text in sources for call in _unbounded_docker_calls(text)]
    assert not unbounded, unbounded


def test_every_curl_in_the_smoke_jobs_has_a_max_time():
    sources = _smoke_sources()
    assert sum(len(_curl_calls(text)) for _, text in sources) >= 3
    unbounded = [(name, call) for name, text in sources for call in _curls_without_max_time(text)]
    assert not unbounded, unbounded


# A `sleep` command anywhere on a line, so `...; sleep 5` and `&& sleep 5` count as a wait too.
_SLEEP = re.compile(r"(?:^\s*|[;&|]\s*|\b(?:do|then|else)\s+)sleep\s+(\d+)", re.MULTILINE)
# The only accepted header of a waiting loop: the deadline alone, or `&&` an attempt cap. `||` would let it run on.
_DEADLINE_LOOP = re.compile(
    r"^(?P<indent>[ \t]*)while (?:\[ \$attempt -lt [\w$]+ \] && )?\[ \$SECONDS -lt \$deadline \]; do[ \t]*\n"
    r"(?P<body>.*?)^(?P=indent)done\b",
    re.MULTILINE | re.DOTALL,
)


def _lib_seconds(name):
    return int(re.search(rf'{name}="\$\{{{name}:-(\d+)\}}"', _LIB.read_text(encoding="utf-8")).group(1))


def _worst_attempt_s(body):
    """The longest one pass of a loop body can take: every probe hangs to its own bound, then the loop sleeps."""
    exec_bound = _lib_seconds("SMOKE_EXEC_TIMEOUT_S") + _lib_seconds("SMOKE_EXEC_KILL_AFTER_S")
    execs = len(re.findall(r"\b(?:fe_ok|compose_exec)\s", body))
    curls = len(re.findall(r"\bcurl\s", body))
    assert execs + curls, f"no probe recognised in the loop body, so its cost is unknown:\n{body}"
    sleeping = sum(int(n) for n in _SLEEP.findall(body))
    return execs * exec_bound + curls * _lib_seconds("SMOKE_HTTP_TIMEOUT_S") + sleeping


def _waiting_steps():
    for path in _smoke_workflows():
        for job in yaml.safe_load(path.read_text("utf-8"))["jobs"].values():
            for step in job.get("steps", []):
                if _SLEEP.search("\n".join(_code_lines(step.get("run", "")))):
                    yield f"{path.name}: {step['name']}", step


def _wait_loop_faults(step):
    """Why a step's wait could be killed before it fails by name; empty when it cannot."""
    run = "\n".join(_code_lines(step["run"]))
    deadlines = [int(n) for n in re.findall(r"deadline=\$\(\(SECONDS \+ (\d+)\)\)", run)]
    bodies = [m.group("body") for m in _DEADLINE_LOOP.finditer(run)]
    if not len(bodies) == len(deadlines) == len(_SLEEP.findall(run)):
        return ["a wait without its own deadline loop"]
    faults = []
    if not all(_SLEEP.search(body) for body in bodies):
        faults.append("a deadline loop that does not hold its wait")
    nested = re.search(r"^\s*(?:for|until)\s", "\n".join(bodies), re.MULTILINE)
    if nested or re.search(r"^\s*for [^\n]*\bseq\b", run, re.MULTILINE):
        faults.append("a loop the deadline does not bound")
    limit = step.get("timeout-minutes", 0) * 60
    pairs = zip(deadlines, bodies)
    faults += [f"deadline {d}s overruns the step" for d, body in pairs if d + _worst_attempt_s(body) >= limit]
    return faults


def test_every_wait_loop_has_its_own_deadline_inside_a_step_timeout():
    """The loop must end and say why before the step is killed: deadline + one worst attempt < the step bound."""
    steps = dict(_waiting_steps())
    assert len(steps) >= 5, sorted(steps)
    faults = {name: _wait_loop_faults(step) for name, step in steps.items()}
    assert not any(faults.values()), faults


@pytest.mark.parametrize(
    "unsafe, safe",
    [
        ("docker compose exec -T svc true", 'bounded "exec svc" docker compose exec -T svc true'),
        (
            "docker compose -f a.yml \\\n  exec -T svc true",
            'bounded "exec svc" \\\n  docker compose -f a.yml \\\n  exec -T svc true',
        ),
    ],
)
def test_the_docker_detector_flags_only_the_unbounded_call(unsafe, safe):
    assert len(_unbounded_docker_calls(unsafe)) == 1
    assert len(_docker_calls(safe)) == 1 and not _unbounded_docker_calls(safe)


@pytest.mark.parametrize(
    "unsafe, safe",
    [
        ("curl -fsS http://localhost/x", "curl -fsS --max-time 5 http://localhost/x"),
        ("curl -fsS \\\n  http://localhost/x", "curl -fsS \\\n  --max-time 5 http://localhost/x"),
        ("curl -s --max-time 5 a && curl -s b", "curl -s --max-time 5 a && curl -s --max-time 5 b"),
    ],
)
def test_the_curl_detector_flags_only_the_call_without_a_max_time(unsafe, safe):
    assert len(_curls_without_max_time(unsafe)) == 1
    assert _curl_calls(safe) and not _curls_without_max_time(safe)


_HEADER = "while [ $SECONDS -lt $deadline ]; do"


def _wait_step(header=_HEADER, minutes=20, wait="sleep 5", after=""):
    run = f"deadline=$((SECONDS + 900))\n{header}\n  fe_ok http://localhost/x && break\n  {wait}\ndone\n{after}"
    return {"run": run, "timeout-minutes": minutes}


@pytest.mark.parametrize(
    "unsafe, safe",
    [
        (_wait_step("while [ $attempt -lt 9 ]; do"), _wait_step()),
        (_wait_step(minutes=15), _wait_step(minutes=17)),
        (
            _wait_step("while [ $attempt -lt 9 ] || \\\n  [ $SECONDS -lt $deadline ]; do"),
            _wait_step("while [ $attempt -lt 9 ] && \\\n  [ $SECONDS -lt $deadline ]; do"),
        ),
        (
            _wait_step(after="while [ ${#pending[@]} -gt 0 ]; do sleep 5; done\n"),
            _wait_step(wait="[ ${#pending[@]} -gt 0 ] && sleep 5"),
        ),
    ],
)
def test_the_wait_loop_detector_flags_only_the_loop_that_can_outlive_its_step(unsafe, safe):
    assert _wait_loop_faults(unsafe)
    assert not _wait_loop_faults(safe)


@pytest.mark.parametrize(
    "comment",
    [
        "# for i in 1 2; do sleep 5; done",
        "# deadline=$((SECONDS + 900))",
        "# waits for the stack \\",
    ],
)
def test_a_comment_does_not_change_the_wait_loop_verdict(comment):
    for step in (_wait_step(), _wait_step(minutes=15)):
        commented = dict(step, run=step["run"].replace(_HEADER, f"{comment}\n{_HEADER}"))
        assert commented["run"] != step["run"]
        assert _wait_loop_faults(commented) == _wait_loop_faults(step)


def _read_only_check(tmp_path, docker, touch_says=None, edit=lambda section: section):
    """Run the hardened step's read-only check against a fake `docker` (and `touch`) on PATH."""
    path = repo_root() / ".github" / "workflows" / "hardened-smoke-test.yml"
    steps = yaml.safe_load(path.read_text("utf-8"))["jobs"]
    run = next(
        s["run"]
        for j in steps.values()
        for s in j.get("steps", [])
        if s.get("name") == "Verify hardened constraints are active"
    )
    preamble = run[: run.index('echo "=== Service status')]  # the shell options and the sourced lib.sh
    section = run[run.index('echo "=== Verify read-only root') : run.index('echo "=== Verify PID limit')]
    fakes = {"docker": docker}
    if touch_says is not None:
        # English only under LC_ALL=C, as the real touch: the check matches the English text of EROFS
        refuse = f'[ "$LC_ALL" = C ] && echo "touch: {touch_says}" >&2 || echo "touch: translated" >&2; exit 1'
        fakes["touch"] = refuse if touch_says else "exit 0"
    for name, body in fakes.items():
        (tmp_path / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (tmp_path / name).chmod(0o755)
    # a non-C locale outside, so only the script's own LC_ALL=C can make touch speak English
    env = dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}", SMOKE_EXEC_TIMEOUT_S="1", LC_ALL="C.UTF-8")
    section = edit(section)
    return subprocess.run(  # nosec B603 B607
        ["bash", "-c", f"{preamble}{section}"],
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


def test_the_read_only_check_needs_lc_all_c_on_the_touch_in_the_container(tmp_path):
    erofs = "cannot touch '/readonly-test': Read-only file system"
    seen = []

    def drop_locale(section):
        seen.append(section.count("LC_ALL=C touch /readonly-test"))
        return section.replace("LC_ALL=C touch", "touch")

    run = _read_only_check(tmp_path, _EXEC_HERE, erofs, edit=drop_locale)
    assert seen == [1], "the exec'd script sets LC_ALL=C for its touch"
    assert run.returncode != 0 and "translated" in run.stdout, run.stdout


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
