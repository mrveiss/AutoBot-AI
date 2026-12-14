# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A hung python-suite test is named, and failed, below the step timeout (#23190).

Stack run 49340859977 shard 7/8 hung at 99% and no test was named. Two halves are pinned: the workflow wiring
(both pytest invocations load the plugin, the timeout sits between faulthandler and the step timeout, the report
step runs after a step timeout) and the plugin's behaviour, with a contrast pair for each.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
import textwrap

import yaml
from repo_tests._paths import repo_root
from repo_tests.ci_faulthandler_timeout_16516_test import _PYTEST_COMMAND

_ROOT = repo_root()
_CI = _ROOT / ".github" / "workflows" / "ci.yml"
_REPORT = _ROOT / "scripts" / "ci" / "pytest_inflight_report.sh"
_PLUGIN = "repo_tests.inflight_test_watch"
_TIMEOUT = "PYTEST_TEST_TIMEOUT_S"
_FAULTHANDLER = "PYTEST_FAULTHANDLER_TIMEOUT_S"


def _job() -> dict:
    return yaml.safe_load(_CI.read_text(encoding="utf-8"))["jobs"]["python-shard"]


def _pytest_steps() -> list[tuple[int, dict, list[str]]]:
    """(index, step, argv) for each step running a pytest command."""
    found = []
    for index, step in enumerate(_job()["steps"]):
        for line in step.get("run", "").replace("\\\n", " ").splitlines():
            if _PYTEST_COMMAND.match(line.strip()):
                found.append((index, step, shlex.split(line.strip())))
    return found


def test_the_sweep_finds_both_invocations():
    assert len(_pytest_steps()) == 2, "FIX THE SWEEP: expected the backend and slm-backend pytest steps"


def test_both_invocations_load_the_plugin():
    for _index, step, argv in _pytest_steps():
        loaded = [b for a, b in zip(argv, argv[1:]) if a == "-p"]
        assert _PLUGIN in loaded, f"{step['name']!r} does not load -p {_PLUGIN}: {loaded}"
        assert 'export PYTEST_INFLIGHT_DIR="$RUNNER_TEMP/pytest-inflight/' in step["run"], step["name"]


def test_the_timeout_sits_between_faulthandler_and_the_step_timeout():
    env = _job()["env"]
    fault, limit = float(env[_FAULTHANDLER]), float(env[_TIMEOUT])
    assert fault < limit, "the faulthandler dump must fire before the test is failed"
    for _index, step, _argv in _pytest_steps():
        step_s = float(step["timeout-minutes"]) * 60
        assert limit <= step_s / 2, f"{step['name']!r}: one hung test would spend over half the step timeout"
    for step in _job()["steps"]:
        assert _TIMEOUT not in step.get("env", {}), f"step {step.get('name')!r} shadows {_TIMEOUT}"


def test_the_report_step_runs_after_both_pytest_steps_and_after_a_timeout():
    steps = _job()["steps"]
    report = [i for i, s in enumerate(steps) if "pytest_inflight_report.sh" in s.get("run", "")]
    assert len(report) == 1, "expected exactly one in-flight report step"
    assert report[0] > max(i for i, _s, _a in _pytest_steps())
    assert steps[report[0]]["if"] in ("${{ !cancelled() }}", "${{ always() }}")
    assert '"$RUNNER_TEMP/pytest-inflight"' in steps[report[0]]["run"]


#: the CI step's own settings must never leak into the inner run
_STRIPPED = ("PYTEST_ADDOPTS", "PYTEST_XDIST_WORKER", "PYTEST_INFLIGHT_DIR", _TIMEOUT, "PYTEST_TEST_TIMEOUT_FOLLOWUP_S")


def _run_inner(tmp_path, source: str, env_extra: dict):
    (tmp_path / "test_inner.py").write_text(textwrap.dedent(source), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in _STRIPPED}
    env.update(PYTHONPATH=str(_ROOT), **env_extra)
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", _PLUGIN, "-p", "no:cacheprovider", "--rootdir", str(tmp_path), "-q"],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120, check=False,
    )


#: one outcome count on pytest's final summary line; "warnings" is deliberately not an outcome
_OUTCOME = re.compile(r"(\d+) (failed|passed|skipped|errors?)\b")


def _outcomes(done) -> dict[str, int]:
    """The inner run's outcome counts, exactly, from its last summary line (#23194).

    A substring such as ``"1 failed, 1 error"`` breaks as soon as the inner run warns: pytest orders the
    line failed, passed, ..., warnings, error, so pytest-asyncio's deprecation notice gave
    ``1 failed, 13 warnings, 1 error`` on the pre-check host. Counting each outcome cannot drift that way.
    """
    lines = [line for line in done.stdout.splitlines() if _OUTCOME.search(line) and " in " in line]
    assert lines, done.stdout + done.stderr
    return {kind.rstrip("s") if kind.startswith("error") else kind: int(n) for n, kind in _OUTCOME.findall(lines[-1])}


_INNER = """
    import os, time

    def test_hangs():
        time.sleep(60)

    def test_quick():
        pass

    def test_sees_itself_in_flight():
        with open(os.path.join(os.environ["PYTEST_INFLIGHT_DIR"], "main"), encoding="utf-8") as f:
            assert f.read() == "test_inner.py::test_sees_itself_in_flight"
"""


def test_a_hung_test_fails_by_name_and_the_others_still_report(tmp_path):
    inflight = tmp_path / "inflight"
    done = _run_inner(tmp_path, _INNER, {_TIMEOUT: "1", "PYTEST_INFLIGHT_DIR": str(inflight)})
    out = done.stdout + done.stderr
    assert _outcomes(done) == {"failed": 1, "passed": 2}, out
    assert "FAILED test_inner.py::test_hangs" in out, out
    assert "still running after 1s" in out and "::error::test_inner.py::test_hangs" in out, out
    assert (inflight / "main").read_text(encoding="utf-8") == "", "the file is emptied once the last test finished"
    dump = (inflight / "main.timeout").read_text(encoding="utf-8")
    assert "::error::test_inner.py::test_hangs" in dump, "the dump is readable before the shard ends"
    assert "hread 0x" in dump, "the dump holds the thread stacks"


def _leftovers(path) -> list[str]:
    return sorted(p.name for p in path.iterdir() if p.name not in ("test_inner.py", "__pycache__"))


_SLEEPY = "import time\n\ndef test_slow_but_fine():\n    time.sleep(2)\n"


def test_the_directory_alone_records_but_never_fails_a_test(tmp_path):
    inflight = tmp_path / "inflight"
    done = _run_inner(tmp_path, _SLEEPY, {"PYTEST_INFLIGHT_DIR": str(inflight)})
    assert _outcomes(done) == {"passed": 1}, done.stdout + done.stderr
    assert sorted(p.name for p in inflight.iterdir()) == ["main"], "recorded, with no timeout dump"


def test_the_timeout_alone_fails_a_hang_but_writes_nothing(tmp_path):
    done = _run_inner(tmp_path, _SLEEPY, {_TIMEOUT: "1"})
    assert _outcomes(done) == {"failed": 1}, done.stdout + done.stderr
    assert _leftovers(tmp_path) == [], "no directory configured"


def test_with_neither_setting_the_plugin_does_nothing(tmp_path):
    done = _run_inner(tmp_path, _SLEEPY, {})
    assert _outcomes(done) == {"passed": 1}, done.stdout + done.stderr
    assert "still running" not in done.stderr
    assert _leftovers(tmp_path) == []


_HANGING_TEARDOWN = """
    import time, pytest

    @pytest.fixture
    def stuck_on_exit():
        yield
        time.sleep(60)

    def test_hangs_then_its_teardown_hangs(stuck_on_exit):
        time.sleep(60)
"""


def test_a_teardown_that_hangs_after_the_failure_is_interrupted_too(tmp_path):
    env = {_TIMEOUT: "1", "PYTEST_TEST_TIMEOUT_FOLLOWUP_S": "1"}
    done = _run_inner(tmp_path, _HANGING_TEARDOWN, env)
    out = done.stdout + done.stderr
    assert _outcomes(done) == {"failed": 1, "error": 1}, out
    assert "test_hangs_then_its_teardown_hangs" in out, out


def test_a_malformed_followup_does_not_abort_the_run(tmp_path):
    done = _run_inner(tmp_path, _SLEEPY, {"PYTEST_TEST_TIMEOUT_FOLLOWUP_S": "soon"})
    assert _outcomes(done) == {"passed": 1}, done.stdout + done.stderr


def _report(directory):
    return subprocess.run(["bash", str(_REPORT), str(directory)], capture_output=True, text=True, check=False)


def test_the_report_names_an_unfinished_test_and_only_that_one(tmp_path):
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "gw3").write_text("repo_tests/x_test.py::test_stuck", encoding="utf-8")
    (tmp_path / "backend" / "gw4").write_text("", encoding="utf-8")
    done = _report(tmp_path)
    assert done.returncode == 0
    assert "::error::pytest backend/gw3 never finished: repo_tests/x_test.py::test_stuck" in done.stdout
    assert "gw4 never finished" not in done.stdout and "1 unfinished" in done.stdout


def test_the_report_is_quiet_when_every_test_finished(tmp_path):
    (tmp_path / "slm").mkdir()
    (tmp_path / "slm" / "gw0").write_text("", encoding="utf-8")
    done = _report(tmp_path)
    assert "::error::" not in done.stdout and "0 unfinished" in done.stdout


def test_the_report_prints_a_timeout_dump_and_does_not_read_it_as_an_id(tmp_path):
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "gw1").write_text("", encoding="utf-8")
    (tmp_path / "backend" / "gw1.timeout").write_text("::error::t::x still running\nThread 0x1", encoding="utf-8")
    done = _report(tmp_path)
    assert "Thread 0x1" in done.stdout and "timeout dump" in done.stdout
    assert "never finished" not in done.stdout and "0 unfinished" in done.stdout
