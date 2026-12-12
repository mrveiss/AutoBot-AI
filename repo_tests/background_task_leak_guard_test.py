# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Session-level cover for the background-task leak guard (#23031).

Each test runs a real child pytest session against a scratch repo, because the verdicts
(stale entries, skipped/deselected tests) are reached in ``pytest_sessionfinish``. The child
tests are plain sync functions that own an event loop and leave it OPEN, which is the state the
guard sees under pytest-asyncio when the body returns. The baseline is synthetic, never the
live file, so the suite stays valid once the real baseline is empty.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from repo_tests._paths import repo_root

_REPO_ROOT = repo_root()
_TIMEOUT = 120
_BASELINE_ENV = "AUTOBOT_BGTASK_LEAK_BASELINE"

_CONFTEST = f"""
import sys
sys.path.insert(0, {str(_REPO_ROOT)!r})
pytest_plugins = ["repo_tests.background_task_leak_guard"]
"""

_TESTS = """
import asyncio
import pytest
from autobot_shared.async_compat import fire_and_forget

_LOOPS = []


async def _sleep():
    await asyncio.sleep(60)


def _spawn(name, drain):
    loop = asyncio.new_event_loop()
    _LOOPS.append(loop)

    async def body():
        task = fire_and_forget(_sleep(), name=name)
        if drain:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    loop.run_until_complete(body())


def test_leaks():
    _spawn("synthetic-leaked-task", drain=False)


def test_drains():
    _spawn("synthetic-drained-task", drain=True)


@pytest.mark.xfail(strict=True)
def test_xfail_leaks():
    _spawn("synthetic-xfail-leaked-task", drain=False)


@pytest.mark.skip(reason="never runs")
def test_skipped():
    pass


def test_clean():
    pass


def test_fails_before_leaking():
    raise AssertionError("fails before it spawns anything")


def test_interrupts_session():
    pytest.exit("stop")
"""


def _scratch(tmp_path: Path, baseline: list[str]) -> Path:
    (tmp_path / "conftest.py").write_text(_CONFTEST, encoding="utf-8")
    (tmp_path / "pytest.ini").write_text("[pytest]\naddopts = -p no:randomly\n", encoding="utf-8")
    (tmp_path / "test_leaks.py").write_text(textwrap.dedent(_TESTS), encoding="utf-8")
    (tmp_path / "baseline.txt").write_text("".join(f"{line}\n" for line in sorted(baseline)), encoding="utf-8")
    return tmp_path


def _run(cwd: Path, nodeids: list[str], *opts: str) -> subprocess.CompletedProcess:
    """Run the scratch file's named tests only; the whole-file form would collect the fail/exit tests."""
    assert nodeids and all("::" in n for n in nodeids), nodeids
    env = dict(os.environ, PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", **{_BASELINE_ENV: str(cwd / "baseline.txt")})
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "--no-header", "-p", "no:cacheprovider", *nodeids, *opts],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        timeout=_TIMEOUT,
        check=False,
    )


def test_unbaselined_leaker_fails_naming_its_tasks(tmp_path):
    result = _run(_scratch(tmp_path, []), ["test_leaks.py::test_leaks"])
    out = result.stdout + result.stderr
    assert result.returncode != 0
    assert "synthetic-leaked-task" in out
    assert "test_leaks.py::test_leaks\tsynthetic-leaked-task" in out  # the baseline-producing line


def test_test_that_drains_its_task_passes(tmp_path):
    result = _run(_scratch(tmp_path, []), ["test_leaks.py::test_drains", "test_leaks.py::test_clean"])
    assert result.returncode == 0, result.stdout
    assert "synthetic-drained-task" not in result.stdout


def test_baselined_leaker_passes_and_is_still_listed(tmp_path):
    result = _run(_scratch(tmp_path, ["test_leaks.py::test_leaks"]), ["test_leaks.py::test_leaks"])
    assert result.returncode == 0, result.stdout
    assert "test_leaks.py::test_leaks\tsynthetic-leaked-task" in result.stdout


def test_stale_baseline_entry_is_reported(tmp_path):
    result = _run(_scratch(tmp_path, ["test_leaks.py::test_drains"]), ["test_leaks.py::test_drains"])
    assert result.returncode != 0
    assert "STALE: test_leaks.py::test_drains" in result.stdout


def test_skipped_or_deselected_entry_is_not_stale(tmp_path):
    entries = ["test_leaks.py::test_skipped", "test_leaks.py::test_drains"]
    deselect = ("--deselect", "test_leaks.py::test_drains", "--deselect", "test_leaks.py::test_leaks")
    selected = [f"test_leaks.py::{n}" for n in ("test_skipped", "test_drains", "test_leaks", "test_clean")]
    result = _run(_scratch(tmp_path, entries), selected, *deselect)
    assert "STALE" not in result.stdout, result.stdout
    assert result.returncode == 0, result.stdout


def test_stale_detection_works_under_xdist(tmp_path):
    pytest.importorskip("xdist")
    scratch = _scratch(tmp_path, ["test_leaks.py::test_drains", "test_leaks.py::test_leaks"])
    result = _run(scratch, ["test_leaks.py::test_drains", "test_leaks.py::test_leaks"], "-n", "2", "-p", "xdist")
    out = result.stdout + result.stderr
    assert result.returncode != 0
    assert "STALE: test_leaks.py::test_drains" in out
    assert "STALE: test_leaks.py::test_leaks" not in out


def test_baselined_test_that_fails_is_not_reported_stale(tmp_path):
    entry = "test_leaks.py::test_fails_before_leaking"
    result = _run(_scratch(tmp_path, [entry]), [entry])
    assert result.returncode == 1, result.stdout
    assert "STALE" not in result.stdout, result.stdout


def test_stale_does_not_overwrite_a_non_ok_exit_status(tmp_path):
    # test_drains runs clean (STALE), then test_interrupts_session reaches sessionfinish with INTERRUPTED (2).
    entries = ["test_leaks.py::test_drains"]
    nodeids = ["test_leaks.py::test_drains", "test_leaks.py::test_interrupts_session"]
    result = _run(_scratch(tmp_path, entries), nodeids)
    assert result.returncode == pytest.ExitCode.INTERRUPTED, result.stdout + result.stderr
    assert "STALE: test_leaks.py::test_drains" in result.stdout, result.stdout


_MASKED_LINE = "LEAK (masked by xfail): test_leaks.py::test_xfail_leaks"
_XFAIL = "test_leaks.py::test_xfail_leaks"


def test_unbaselined_xfail_leaker_is_reported_masked_and_fails_the_session(tmp_path):
    result = _run(_scratch(tmp_path, []), [_XFAIL])
    assert result.returncode == pytest.ExitCode.TESTS_FAILED, result.stdout + result.stderr
    assert _MASKED_LINE in result.stdout, result.stdout


def test_baselined_xfail_leaker_is_not_reported_masked(tmp_path):
    result = _run(_scratch(tmp_path, [_XFAIL]), [_XFAIL])
    assert "masked by xfail" not in result.stdout, result.stdout


def test_masked_xfail_leak_is_detected_under_xdist(tmp_path):
    pytest.importorskip("xdist")
    result = _run(_scratch(tmp_path, []), [_XFAIL, "test_leaks.py::test_clean"], "-n", "2", "-p", "xdist")
    out = result.stdout + result.stderr
    assert result.returncode == pytest.ExitCode.TESTS_FAILED, out
    assert out.count(_MASKED_LINE) == 1, out
