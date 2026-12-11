# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""scripts/ci/pytest_crash_gate.sh against fixture pytest logs (#23050).

A worker killed during collection ends the run with exit 5 ("no tests collected"); the gate must name it as a
crash, and keep a genuinely empty shard and an ordinary failure distinct.
"""

from __future__ import annotations

import subprocess  # nosec B404  # fixed argv, no shell
from pathlib import Path

_SCRIPT = Path(__file__).with_name("pytest_crash_gate.sh")
# The lines job 149797155044 printed (xdist dsession.py report_line, then the summary banner).
_NODE_DOWN = "[gw0] node down: Not properly terminated\n\nworker gw0 crashed and worker restarting disabled\n"
_BANNER = "=========== xdist: worker gw0 crashed and worker restarting disabled ===========\n"
_SUMMARY = "3 skipped, 50 warnings in 348.56s\n"


def _gate(tmp_path, log_text, status, *flags):
    log = tmp_path / "pytest.log"
    if log_text is not None:
        log.write_text(log_text, encoding="utf-8")
    argv = ["bash", str(_SCRIPT), str(status), str(log), *flags]
    return subprocess.run(argv, capture_output=True, text=True, check=False)


def test_a_crash_naming_its_test_fails_with_worker_and_test(tmp_path):
    log = "worker 'gw1' crashed while running 'tests/a_test.py::test_x[p]'\n" + _NODE_DOWN
    done = _gate(tmp_path, log, 1)
    assert done.returncode == 1
    assert "::error::xdist worker crashed" in done.stdout
    assert "gw1 while running tests/a_test.py::test_x[p]" in done.stdout
    assert "OOM / cgroup memory events" in done.stdout


def test_a_crash_during_collection_is_a_crash_not_an_empty_shard(tmp_path):
    done = _gate(tmp_path, _NODE_DOWN + _SUMMARY, 5)
    assert done.returncode == 1
    assert "gw0 while running nothing known (during collection)" in done.stdout
    assert "no tests collected" not in done.stdout
    assert "OOM / cgroup memory events" in done.stdout


def test_a_crash_fails_even_when_the_tolerance_flag_is_given(tmp_path):
    assert _gate(tmp_path, _NODE_DOWN, 5, "--empty-ok").returncode == 1


def test_an_empty_shard_keeps_its_own_error_and_exit_5(tmp_path):
    done = _gate(tmp_path, "no tests ran in 0.10s\n", 5)
    assert done.returncode == 5
    assert "::error::pytest exit 5: no tests collected and no xdist worker crashed" in done.stdout
    assert "crashed" not in done.stdout.replace("no xdist worker crashed", "")


def test_an_empty_shard_is_silent_when_the_caller_tolerates_it(tmp_path):
    done = _gate(tmp_path, "no tests ran in 0.10s\n", 5, "--empty-ok")
    assert (done.returncode, done.stdout) == (5, "")


def test_a_normal_failure_passes_its_status_through_unannounced(tmp_path):
    done = _gate(tmp_path, "1 failed, 9 passed in 3.0s\n", 1)
    assert (done.returncode, done.stdout) == (1, "")


def test_a_clean_run_exits_zero(tmp_path):
    assert _gate(tmp_path, "10 passed in 3.0s\n", 0).returncode == 0


def test_every_crashed_worker_is_named(tmp_path):
    log = "worker 'gw0' crashed while running 'a_test.py::t0'\nworker 'gw1' crashed while running 'b_test.py::t1'\n"
    done = _gate(tmp_path, log + _NODE_DOWN, 1)
    assert done.returncode == 1
    assert "gw0 while running a_test.py::t0; gw1 while running b_test.py::t1" in done.stdout


def test_the_summary_banner_alone_names_a_collection_crash(tmp_path):
    done = _gate(tmp_path, _BANNER + _SUMMARY, 5)
    assert done.returncode == 1
    assert "gw0 while running nothing known (during collection)" in done.stdout


def test_crash_text_in_a_passing_run_stays_silent(tmp_path):
    done = _gate(tmp_path, _NODE_DOWN + _BANNER + _SUMMARY, 0)
    assert (done.returncode, done.stdout) == (0, "")


def test_crash_text_inside_other_output_is_not_a_crash(tmp_path):
    done = _gate(tmp_path, "E   AssertionError: saw worker gw0 crashed and worker restarting disabled\n", 1)
    assert (done.returncode, done.stdout) == (1, "")


def test_a_missing_log_with_exit_5_says_it_cannot_tell(tmp_path):
    done = _gate(tmp_path, None, 5)
    assert done.returncode == 5
    assert "pytest log is missing - cannot tell a crash from an empty shard" in done.stdout
    assert "split group is empty" not in done.stdout


def test_a_missing_log_passes_the_status_through(tmp_path):
    done = _gate(tmp_path, None, 1)
    assert (done.returncode, done.stdout) == (1, "")


def test_a_missing_log_with_exit_5_is_silent_when_tolerated(tmp_path):
    done = _gate(tmp_path, None, 5, "--empty-ok")
    assert (done.returncode, done.stdout) == (5, "")


def test_a_double_quoted_nodeid_is_named(tmp_path):
    log = "worker 'gw1' crashed while running \"tests/a_test.py::test_x[it's]\"\n"
    done = _gate(tmp_path, log, 1)
    assert done.returncode == 1
    assert "gw1 while running tests/a_test.py::test_x[it's]" in done.stdout
