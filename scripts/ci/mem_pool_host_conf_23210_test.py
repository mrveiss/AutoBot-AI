# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""scripts/ci/mem_pool_host_conf.sh derives a host's pool and lease from fake /proc and MemoryMax inputs (#23210).

The fake ci.yml holds PYTEST_WORKER_MB 3000 and CI_MEMORY_RESERVE_MB 1000, so n workers lease n * 3000 + 1000 MB.
A fake `systemctl` prints the unit's MemoryMax. Nothing touches the real /proc, systemd or home.
"""

from __future__ import annotations

import os
import subprocess  # nosec B404  # fixed argv, no shell
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).with_name("mem_pool_host_conf.sh")
_CI_YML = "env:\n  PYTEST_WORKER_MB: 3000\n  CI_MEMORY_RESERVE_MB: 1000\n"


_UNIT = "runner.service"
# argv must be exactly `show -p <LoadState|MemoryMax> --value <unit>`; any other shape exits 97 and fails the test
_FAKE_SYSTEMCTL = """#!/usr/bin/env bash
[[ "$#" == 5 && "$1" == show && "$2" == -p && "$4" == --value && "$5" == "{unit}" ]] || exit 97
case "$3" in
  LoadState) echo '{load_state}' ;;
  MemoryMax) echo '{memory_max}' ;;
  *) exit 97 ;;
esac
"""


def _setup(tmp_path, mem_kb=20 * 1024 * 1024, memory_max="infinity", ci_yml=_CI_YML, load_state="loaded"):
    proc = tmp_path / "proc"
    proc.mkdir()
    (proc / "meminfo").write_text(f"MemTotal:       {mem_kb} kB\nMemFree:  1 kB\n", encoding="utf-8")
    systemctl = tmp_path / "systemctl"
    systemctl.write_text(
        _FAKE_SYSTEMCTL.format(unit=_UNIT, load_state=load_state, memory_max=memory_max), encoding="utf-8"
    )
    systemctl.chmod(0o755)
    (tmp_path / "ci.yml").write_text(ci_yml, encoding="utf-8")


def _run(tmp_path, *args, real_ci_yml=False, **setup):
    _setup(tmp_path, **setup)
    env = {
        **{k: v for k, v in os.environ.items() if k not in ("CI_RUNNER_UNIT", "CI_MEM_POOL_DIR", "CI_YML")},
        "PROC_ROOT": str(tmp_path / "proc"),
        "SYSTEMCTL": str(tmp_path / "systemctl"),
        "CI_MEM_POOL_DIR": str(tmp_path / "pool"),
        "HOME": str(tmp_path / "home"),
    }
    if not real_ci_yml:
        env["CI_YML"] = str(tmp_path / "ci.yml")
    return subprocess.run(["bash", str(_SCRIPT), *args], env=env, capture_output=True, text=True, check=False)


def _keys(stdout: str) -> dict[str, str]:
    return dict(line.split("=") for line in stdout.splitlines() if line and not line.startswith("#"))


def test_without_a_unit_the_pool_is_memtotal_minus_the_reserve(tmp_path):
    done = _run(tmp_path, mem_kb=20 * 1024 * 1024)  # 20480 MB total
    assert done.returncode == 0, done.stderr
    # pool 19480 MB; the default 2 workers fit, so the lease is 2 * 3000 + 1000
    assert _keys(done.stdout) == {"CI_MEM_POOL_MB": "19480", "CI_MEM_LEASE_SHARD_MB": "7000"}


def test_the_unit_memory_max_is_the_pool(tmp_path):
    done = _run(tmp_path, "--unit", _UNIT, memory_max=str(12 * 1024 * 1024 * 1024))
    assert done.returncode == 0, done.stderr
    assert _keys(done.stdout) == {"CI_MEM_POOL_MB": "12288", "CI_MEM_LEASE_SHARD_MB": "7000"}


def test_an_infinite_memory_max_falls_back_to_memtotal_minus_the_reserve(tmp_path):
    done = _run(tmp_path, "--unit", _UNIT, memory_max="infinity")
    assert done.returncode == 0, done.stderr
    assert _keys(done.stdout)["CI_MEM_POOL_MB"] == "19480"


def test_the_uint64_maximum_means_no_limit(tmp_path):
    done = _run(tmp_path, "--unit", _UNIT, memory_max="18446744073709551615")
    assert done.returncode == 0, done.stderr
    assert _keys(done.stdout)["CI_MEM_POOL_MB"] == "19480" and "no finite MemoryMax" in done.stderr


def test_the_branch_taken_is_said_on_stderr(tmp_path):
    finite = _run(tmp_path, "--unit", _UNIT, memory_max=str(12 * 1024**3))
    assert "finite MemoryMax: pool = MemoryMax" in finite.stderr
    (tmp_path / "none").mkdir()
    assert "no --unit: pool = MemTotal - reserve" in _run(tmp_path / "none").stderr


def test_an_unloaded_unit_is_an_error_not_a_fallback(tmp_path):
    done = _run(tmp_path, "--unit", _UNIT, load_state="not-found")
    assert done.returncode == 1 and "not loaded" in done.stderr
    assert done.stdout == ""


def test_the_script_reads_the_real_ci_yml(tmp_path):
    """The generator's two inputs must stay literal `NAME: <digits>` lines in ci.yml; a reshaped line fails here."""
    done = _run(tmp_path, real_ci_yml=True)
    assert done.returncode == 0, done.stderr
    keys = _keys(done.stdout)
    assert int(keys["CI_MEM_LEASE_SHARD_MB"]) <= int(keys["CI_MEM_POOL_MB"])


def test_a_memory_max_above_memtotal_is_capped_at_memtotal(tmp_path):
    done = _run(tmp_path, "--unit", _UNIT, memory_max=str(64 * 1024**3))
    assert _keys(done.stdout)["CI_MEM_POOL_MB"] == "20480"


def test_workers_flag_sets_the_lease_and_a_small_pool_clamps_it(tmp_path):
    assert _keys(_run(tmp_path, "--workers", "3").stdout)["CI_MEM_LEASE_SHARD_MB"] == "10000"
    (tmp_path / "small").mkdir()
    small = _run(tmp_path / "small", "--workers", "5", mem_kb=6 * 1024 * 1024)
    # 6144 MB total: pool 5144, (5144 - 1000) / 3000 = 1 worker fits, so the lease is 4000
    assert _keys(small.stdout) == {"CI_MEM_POOL_MB": "5144", "CI_MEM_LEASE_SHARD_MB": "4000"}


def test_print_mode_writes_nothing(tmp_path):
    done = _run(tmp_path)
    assert done.returncode == 0, done.stderr
    assert not (tmp_path / "pool").exists()


def test_write_puts_host_conf_in_the_pool_dir_atomically(tmp_path):
    done = _run(tmp_path, "--write")
    assert done.returncode == 0, done.stderr
    written = (tmp_path / "pool" / "host.conf").read_text(encoding="utf-8")
    assert _keys(written) == {"CI_MEM_POOL_MB": "19480", "CI_MEM_LEASE_SHARD_MB": "7000"}
    assert [p.name for p in (tmp_path / "pool").iterdir()] == ["host.conf"]  # no temp file left behind


def test_write_defaults_to_the_home_pool_dir(tmp_path):
    _setup(tmp_path)
    env = {k: v for k, v in os.environ.items() if k != "CI_MEM_POOL_DIR"}
    env.update(PROC_ROOT=str(tmp_path / "proc"), CI_YML=str(tmp_path / "ci.yml"), HOME=str(tmp_path / "home"))
    done = subprocess.run(["bash", str(_SCRIPT), "--write"], env=env, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "home" / ".ci-mem-pool" / "host.conf").is_file()


@pytest.mark.parametrize(
    ("args", "setup", "message"),
    [
        (["--workers", "0"], {}, "--workers"),
        (["--workers", "two"], {}, "--workers"),
        ([], {"mem_kb": "lots"}, "MemTotal"),
        ([], {"mem_kb": 1024 * 3}, "cannot hold one worker"),
        (["--unit", _UNIT], {"memory_max": "12G"}, "MemoryMax"),
        ([], {"ci_yml": "env:\n  PYTEST_WORKER_MB: 3000\n"}, "CI_MEMORY_RESERVE_MB"),
        ([], {"ci_yml": "env:\n  PYTEST_WORKER_MB: big\n  CI_MEMORY_RESERVE_MB: 1000\n"}, "PYTEST_WORKER_MB"),
    ],
)
def test_malformed_inputs_fail_loudly_and_write_nothing(tmp_path, args, setup, message):
    done = _run(tmp_path, *args, "--write", **setup)
    assert done.returncode == 1
    assert message in done.stderr
    assert not (tmp_path / "pool").exists()


def test_an_unknown_argument_is_a_usage_error(tmp_path):
    assert _run(tmp_path, "--bogus").returncode == 2
