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


_HANDLERS = ("${{ !cancelled() }}", "${{ always() }}")


def _job() -> dict:
    return yaml.safe_load(_CI.read_text(encoding="utf-8"))["jobs"]["python-shard"]


def _pytest_steps(job: dict) -> list[tuple[int, dict, list[str]]]:
    """(index, step, argv) for each step of a job running a pytest command."""
    found = []
    for index, step in enumerate(job["steps"]):
        for line in step.get("run", "").replace("\\\n", " ").splitlines():
            if _PYTEST_COMMAND.match(line.strip()):
                found.append((index, step, shlex.split(line.strip())))
    return found


def _plugin_violations(job: dict) -> list[str]:
    bad = []
    for _index, step, argv in _pytest_steps(job):
        loaded = [b for a, b in zip(argv, argv[1:]) if a == "-p"]
        if _PLUGIN not in loaded:
            bad.append(f"{step['name']!r} does not load -p {_PLUGIN}")
        if 'export PYTEST_INFLIGHT_DIR="$RUNNER_TEMP/pytest-inflight/' not in step["run"]:
            bad.append(f"{step['name']!r} does not export PYTEST_INFLIGHT_DIR")
    return bad


def _timeout_violations(job: dict) -> list[str]:
    bad = []
    fault, limit = float(job["env"][_FAULTHANDLER]), float(job["env"][_TIMEOUT])
    if fault >= limit:
        bad.append("the timeout is not above faulthandler, so the dump would not fire first")
    for _index, step, _argv in _pytest_steps(job):
        if limit > float(step["timeout-minutes"]) * 60 / 2:
            bad.append(f"{step['name']!r}: one hung test would spend over half the step timeout")
    bad += [f"step {s.get('name')!r} shadows {_TIMEOUT}" for s in job["steps"] if _TIMEOUT in s.get("env", {})]
    return bad


def _report_violations(job: dict) -> list[str]:
    steps = job["steps"]
    report = [i for i, s in enumerate(steps) if "pytest_inflight_report.sh" in s.get("run", "")]
    if len(report) != 1:
        return [f"expected exactly one in-flight report step, found {len(report)}"]
    bad = []
    if report[0] < max(i for i, _s, _a in _pytest_steps(job)):
        bad.append("the report step runs before a pytest step")
    if steps[report[0]].get("if") not in _HANDLERS:
        bad.append("the report step does not run after a step timeout")
    if '"$RUNNER_TEMP/pytest-inflight"' not in steps[report[0]]["run"]:
        bad.append("the report step reads a different directory")
    return bad


def test_the_sweep_finds_both_invocations():
    assert len(_pytest_steps(_job())) == 2, "FIX THE SWEEP: expected the backend and slm-backend pytest steps"


def test_both_invocations_load_the_plugin():
    assert _plugin_violations(_job()) == []


def test_the_timeout_sits_between_faulthandler_and_the_step_timeout():
    assert _timeout_violations(_job()) == []


def test_the_report_step_runs_after_both_pytest_steps_and_after_a_timeout():
    assert _report_violations(_job()) == []


def _fixture_pytest_step(name: str, plugin: bool = True) -> dict:
    flags = f"-p repo_tests.stable_shard {'-p ' + _PLUGIN if plugin else ''}"
    run = f'export PYTEST_INFLIGHT_DIR="$RUNNER_TEMP/pytest-inflight/{name}"\npython -m pytest x {flags} -q\n'
    return {"name": name, "timeout-minutes": 35, "run": run}


_REPORT_STEP = {
    "name": "report",
    "if": "${{ !cancelled() }}",
    "run": 'bash scripts/ci/pytest_inflight_report.sh "$RUNNER_TEMP/pytest-inflight"',
}


def _fixture_job(**changes) -> dict:
    job = {
        "env": {_FAULTHANDLER: 600, _TIMEOUT: 720},
        "steps": [_fixture_pytest_step("backend"), _fixture_pytest_step("slm"), dict(_REPORT_STEP)],
    }
    job.update(changes)
    return job


def _all_violations(job: dict) -> list[str]:
    return _plugin_violations(job) + _timeout_violations(job) + _report_violations(job)


def test_valid_wiring_trips_no_detector():
    assert _all_violations(_fixture_job()) == []


def test_a_missing_plugin_flag_trips_the_plugin_detector():
    steps = [_fixture_pytest_step("backend", plugin=False), _fixture_pytest_step("slm"), dict(_REPORT_STEP)]
    job = _fixture_job(steps=steps)
    assert [v for v in _plugin_violations(job) if "backend" in v and "-p" in v]


def test_a_timeout_at_or_below_faulthandler_trips_the_ordering_detector():
    for limit in (600, 500):
        job = _fixture_job(env={_FAULTHANDLER: 600, _TIMEOUT: limit})
        assert any("faulthandler" in v for v in _timeout_violations(job)), limit


def test_a_timeout_over_half_the_step_timeout_trips_the_budget_detector():
    job = _fixture_job(env={_FAULTHANDLER: 600, _TIMEOUT: 1100})
    assert any("half the step timeout" in v for v in _timeout_violations(job))


def test_a_step_that_shadows_the_timeout_trips_the_shadow_detector():
    steps = [dict(_fixture_pytest_step("backend"), env={_TIMEOUT: 5}), _fixture_pytest_step("slm"), dict(_REPORT_STEP)]
    assert any("shadows" in v for v in _timeout_violations(_fixture_job(steps=steps)))


def test_a_report_step_before_a_pytest_step_trips_the_order_detector():
    steps = [_fixture_pytest_step("backend"), dict(_REPORT_STEP), _fixture_pytest_step("slm")]
    assert any("before a pytest step" in v for v in _report_violations(_fixture_job(steps=steps)))


def test_a_report_step_with_the_wrong_if_trips_the_condition_detector():
    for condition in ("${{ success() }}", None):
        report = {**_REPORT_STEP, "if": condition}
        job = _fixture_job(steps=[_fixture_pytest_step("backend"), _fixture_pytest_step("slm"), report])
        assert any("step timeout" in v for v in _report_violations(job)), condition


def test_no_report_step_trips_the_presence_detector():
    job = _fixture_job(steps=[_fixture_pytest_step("backend"), _fixture_pytest_step("slm")])
    assert any("exactly one" in v for v in _report_violations(job))


#: the CI step's own settings must never leak into the inner run
_STRIPPED = ("PYTEST_ADDOPTS", "PYTEST_XDIST_WORKER", "PYTEST_INFLIGHT_DIR", _TIMEOUT, "PYTEST_TEST_TIMEOUT_FOLLOWUP_S")


def _run_inner(tmp_path, source: str, env_extra: dict):
    (tmp_path / "test_inner.py").write_text(textwrap.dedent(source), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in _STRIPPED}
    env.update(PYTHONPATH=str(_ROOT), **env_extra)
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", _PLUGIN, "-p", "no:cacheprovider", "--rootdir", str(tmp_path), "-q"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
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


def test_an_over_bound_timeout_leaves_the_plugin_off(tmp_path):
    done = _run_inner(tmp_path, _SLEEPY, {_TIMEOUT: "1e100"})
    assert _outcomes(done) == {"passed": 1}, done.stdout + done.stderr


def test_an_over_bound_followup_does_not_break_the_run(tmp_path):
    done = _run_inner(tmp_path, _INNER_HANG, {_TIMEOUT: "1", "PYTEST_TEST_TIMEOUT_FOLLOWUP_S": "1e100"})
    assert _outcomes(done) == {"failed": 1}, done.stdout + done.stderr
    assert "OverflowError" not in done.stdout + done.stderr, done.stdout + done.stderr


def _leftovers(path) -> list[str]:
    return sorted(p.name for p in path.iterdir() if p.name not in ("test_inner.py", "__pycache__"))


_INNER_HANG = "import time\n\ndef test_hangs():\n    time.sleep(60)\n"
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
