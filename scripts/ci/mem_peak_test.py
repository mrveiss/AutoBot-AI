# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""scripts/ci/mem_peak.sh, the peak a leased job really used (#23051), driven through mem_lease.sh.

The job's cgroup is a temporary directory. Where a test needs the sampler at a known point, a stand-in ``sleep``
counts its polls, or a stand-in ``awk`` holds one memory reading back until the test lets it go.
"""

from __future__ import annotations

import shutil
import subprocess  # nosec B404  # fixed argv, no shell
import time
from pathlib import Path
from typing import Callable

from scripts.ci.mem_lease_test import _SCRIPT, _env, _ledger

# The first memory.stat reading after $GATE appears waits, its figure already read, for $GATE.release.
_GATED_AWK = """#!/usr/bin/env bash
out="$({awk} "$@")"
rc=$?
case "${{!#}}" in
  */memory.stat)
    if mv "$GATE" "$GATE.held" 2>/dev/null; then
      for _ in $(seq 600); do [[ -e "$GATE.release" ]] && break; {sleep} 0.05; done
    fi ;;
esac
printf '%s' "$out"
exit "$rc"
"""
_COUNTED_SLEEP = """#!/usr/bin/env bash
echo . >>"$TICKS"
exec {sleep} "$@"
"""


def _peak_env(tmp_path, runner="r1"):
    """A job whose cgroup reads 700 MB anon + 100 MB shmem (and 5000 MB of page cache, which does not count)."""
    proc = tmp_path / "proc"
    (proc / "self").mkdir(parents=True)
    (proc / "self" / "cgroup").write_text("0::/runner.service\n", encoding="utf-8")
    group = tmp_path / "cg" / "runner.service"
    group.mkdir(parents=True)
    _set_use(tmp_path, 700)
    temp = tmp_path / "runner_temp"
    temp.mkdir()
    return {
        **_env(tmp_path, runner),
        "CI_MEM_PEAK_POLL_S": "0.1",
        "CI_MEM_LEASED_MB": "900",
        "CGROUP_ROOT": str(tmp_path / "cg"),
        "RUNNER_TEMP": str(temp),
    }


def _stand_in(tmp_path, env, name, body):
    """Put a command called *name* ahead of the real one on the job's PATH."""
    folder = tmp_path / "bin"
    folder.mkdir(exist_ok=True)
    (folder / name).write_text(body.format(awk=shutil.which("awk"), sleep=shutil.which("sleep")), encoding="utf-8")
    (folder / name).chmod(0o755)
    env["PATH"] = f"{folder}:{env['PATH']}"


def _set_use(tmp_path, anon_mb):
    mib = 1024 * 1024
    stat = tmp_path / "cg" / "runner.service" / "memory.stat"
    rows = f"anon {anon_mb * mib}\nfile {5000 * mib}\nshmem {100 * mib}\n"
    stat.with_suffix(".new").write_text(rows, encoding="utf-8")
    stat.with_suffix(".new").replace(stat)


def _peak_run(env, *command):
    return subprocess.run(["bash", str(_SCRIPT), *command], env=env, capture_output=True, text=True, check=False)


def _wait_until(done: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if done():
            return
        time.sleep(0.05)
    raise AssertionError(f"never happened: {what}")


def _wait_for_peak(env, value):
    peak = Path(env["RUNNER_TEMP"]) / "mem-peak"
    _wait_until(lambda: peak.read_text(encoding="utf-8").split()[-1:] == [value], f"a recorded peak of {value} MB")


def _samplers(env) -> int:
    """Processes sampling into this job's file; a sampler's own subshells count with it for an instant."""
    wanted = str(Path(env["RUNNER_TEMP"]) / "mem-peak").encode()
    found = 0
    for command in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            words = command.read_bytes().split(b"\0")
        except OSError:
            continue
        found += b"sample" in words and wanted in words
    return found


def _held_sampler(tmp_path):
    """A lease whose sampler has read 800 MB and not yet published it."""
    env = {**_peak_env(tmp_path), "GATE": str(tmp_path / "gate")}
    _stand_in(tmp_path, env, "awk", _GATED_AWK)
    Path(env["GATE"]).touch()
    assert _peak_run(env, "acquire", "900").returncode == 0
    _wait_until(Path(f"{env['GATE']}.held").exists, "the sampler's first reading")
    return env


def test_the_release_reports_the_highest_use_not_the_last(tmp_path):
    env = {**_peak_env(tmp_path), "TICKS": str(tmp_path / "ticks")}
    _stand_in(tmp_path, env, "sleep", _COUNTED_SLEEP)
    ticks = Path(env["TICKS"])
    assert _peak_run(env, "acquire", "900").returncode == 0
    _wait_for_peak(env, "800")
    _set_use(tmp_path, 750)
    _wait_for_peak(env, "850")
    _set_use(tmp_path, 10)
    seen = len(ticks.read_text(encoding="utf-8").splitlines())
    # the second poll from here started after the low figure was in place
    _wait_until(lambda: len(ticks.read_text(encoding="utf-8").splitlines()) >= seen + 2, "a poll of the low figure")
    done = _peak_run(env, "release")
    assert done.returncode == 0, done.stderr
    assert "highest sampled memory use 850 MB of the 900 MB leased" in done.stdout
    assert not (Path(env["RUNNER_TEMP"]) / "mem-peak").exists()
    assert _ledger(tmp_path) == []


def test_a_replaced_lease_reports_only_its_own_readings(tmp_path):
    env = _held_sampler(tmp_path)
    _set_use(tmp_path, 10)
    assert _peak_run(env, "acquire", "900").returncode == 0
    _wait_for_peak(env, "110")
    Path(f"{env['GATE']}.release").touch()
    _wait_until(lambda: _samplers(env) == 1, "the replaced lease's sampler ending")
    done = _peak_run(env, "release")
    assert "highest sampled memory use 110 MB" in done.stdout, done.stdout


def test_a_reading_in_flight_at_release_does_not_bring_the_file_back(tmp_path):
    env = _held_sampler(tmp_path)
    assert _peak_run(env, "release").returncode == 0
    Path(f"{env['GATE']}.release").touch()
    _wait_until(lambda: _samplers(env) == 0, "the sampler ending after the release")
    assert not (Path(env["RUNNER_TEMP"]) / "mem-peak").exists()


def test_a_host_without_a_memory_figure_still_leases_and_releases(tmp_path):
    env = _peak_env(tmp_path)
    (tmp_path / "cg" / "runner.service" / "memory.stat").unlink()
    assert _peak_run(env, "acquire", "900").returncode == 0
    done = _peak_run(env, "release")
    assert done.returncode == 0, done.stderr
    assert "memory use was not measured" in done.stdout
    assert _ledger(tmp_path) == []


def test_no_peak_is_sampled_unless_the_workflow_asks(tmp_path):
    env = _peak_env(tmp_path)
    del env["CI_MEM_PEAK_POLL_S"]
    assert _peak_run(env, "acquire", "900").returncode == 0
    assert list(Path(env["RUNNER_TEMP"]).iterdir()) == []
