# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""scripts/ci/mem_lease.sh, driven against a temp pool directory (#22975).

One pool of CI_MEM_POOL_MB is shared by every runner on the host; a lease is admitted only while the sum of
all leases fits. The tests use a 1000 MB pool, a 1 s poll and a short timeout, and never touch a real home.
"""

from __future__ import annotations

import os
import subprocess  # nosec B404  # fixed argv, no shell
import time
from pathlib import Path

_SCRIPT = Path(__file__).with_name("mem_lease.sh")
_POOL_MB = 1000


def _run(tmp_path, command, runner="r1", timeout_s=3, max_age_s=7200, job="job"):
    env = {
        **os.environ,
        "CI_MEM_POOL_DIR": str(tmp_path / "pool"),
        "CI_MEM_POOL_MB": str(_POOL_MB),
        "CI_MEM_LEASE_POLL_S": "1",
        "CI_MEM_LEASE_TIMEOUT_S": str(timeout_s),
        "CI_MEM_LEASE_MAX_AGE_S": str(max_age_s),
        "RUNNER_NAME": runner,
        "GITHUB_RUN_ID": "42",
        "GITHUB_JOB": job,
        "GITHUB_ENV": str(tmp_path / "github_env"),
    }
    return subprocess.run(["bash", str(_SCRIPT), *command], env=env, capture_output=True, text=True, check=False)


def _ledger(tmp_path) -> list[list[str]]:
    path = tmp_path / "pool" / "ledger"
    if not path.exists():
        return []
    return [line.split() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _seed(tmp_path, lines) -> None:
    (tmp_path / "pool").mkdir(exist_ok=True)
    (tmp_path / "pool" / "ledger").write_text("".join(f"{x}\n" for x in lines), encoding="utf-8")


def test_acquire_within_the_pool_records_the_lease_and_exports_it(tmp_path):
    done = _run(tmp_path, ["acquire", "600"])
    assert done.returncode == 0, done.stderr
    assert "::notice::" in done.stdout
    (row,) = _ledger(tmp_path)
    assert row[:2] == ["r1", "600"] and row[3] == "42/job"
    assert "CI_MEM_LEASED_MB=600" in (tmp_path / "github_env").read_text(encoding="utf-8")


def test_two_runners_share_the_pool_up_to_its_size(tmp_path):
    assert _run(tmp_path, ["acquire", "600"], runner="r1").returncode == 0
    assert _run(tmp_path, ["acquire", "400"], runner="r2").returncode == 0
    assert sorted(r[0] for r in _ledger(tmp_path)) == ["r1", "r2"]


def test_a_full_pool_blocks_then_times_out_with_an_error(tmp_path):
    assert _run(tmp_path, ["acquire", "600"], runner="r1").returncode == 0
    started = time.monotonic()
    blocked = _run(tmp_path, ["acquire", "500"], runner="r2", timeout_s=2)
    assert blocked.returncode != 0
    assert "::error::" in blocked.stderr
    assert time.monotonic() - started >= 2
    assert [r[0] for r in _ledger(tmp_path)] == ["r1"]


def test_a_blocked_acquire_proceeds_once_room_is_released(tmp_path):
    assert _run(tmp_path, ["acquire", "600"], runner="r1").returncode == 0
    waiter = subprocess.Popen(  # nosec B603  # fixed argv
        ["bash", str(_SCRIPT), "acquire", "500"],
        env={
            **os.environ,
            "CI_MEM_POOL_DIR": str(tmp_path / "pool"),
            "CI_MEM_POOL_MB": str(_POOL_MB),
            "CI_MEM_LEASE_POLL_S": "1",
            "CI_MEM_LEASE_TIMEOUT_S": "20",
            "CI_MEM_LEASE_MAX_AGE_S": "7200",
            "RUNNER_NAME": "r2",
            "GITHUB_ENV": str(tmp_path / "env2"),
        },
        stdout=subprocess.PIPE,
        text=True,
    )
    time.sleep(1.5)
    assert waiter.poll() is None
    assert _run(tmp_path, ["release"], runner="r1").returncode == 0
    assert waiter.wait(timeout=15) == 0
    assert [r[0] for r in _ledger(tmp_path)] == ["r2"]


def test_a_lease_larger_than_the_pool_fails_at_once(tmp_path):
    done = _run(tmp_path, ["acquire", str(_POOL_MB + 1)])
    assert done.returncode != 0 and "::error::" in done.stderr


def test_same_runner_acquire_replaces_its_old_lease(tmp_path):
    _seed(tmp_path, [f"r1 900 {int(time.time())} 7/crashed", f"r2 50 {int(time.time())} 8/other"])
    assert _run(tmp_path, ["acquire", "900"], runner="r1").returncode == 0
    rows = {r[0]: r for r in _ledger(tmp_path)}
    assert rows["r1"][1] == "900" and rows["r1"][3] == "42/job" and rows["r2"][1] == "50"
    assert len(_ledger(tmp_path)) == 2


def test_stale_leases_are_reaped(tmp_path):
    _seed(tmp_path, [f"old 900 {int(time.time()) - 500} 7/stuck"])
    done = _run(tmp_path, ["acquire", "900"], runner="r1", max_age_s=100)
    assert done.returncode == 0, done.stderr
    assert [r[0] for r in _ledger(tmp_path)] == ["r1"]


def test_a_fresh_lease_is_not_reaped(tmp_path):
    _seed(tmp_path, [f"old 900 {int(time.time())} 7/live"])
    assert _run(tmp_path, ["acquire", "900"], runner="r1", timeout_s=1).returncode != 0


def test_release_drops_only_this_runner_and_is_idempotent(tmp_path):
    assert _run(tmp_path, ["acquire", "300"], runner="r1").returncode == 0
    assert _run(tmp_path, ["acquire", "300"], runner="r2").returncode == 0
    for _ in range(2):
        assert _run(tmp_path, ["release"], runner="r1").returncode == 0
    assert [r[0] for r in _ledger(tmp_path)] == ["r2"]


def test_release_with_no_pool_at_all_succeeds(tmp_path):
    assert _run(tmp_path, ["release"]).returncode == 0


def test_settings_are_required_not_defaulted(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("CI_MEM_")}
    env.update({"RUNNER_NAME": "r1", "CI_MEM_POOL_DIR": str(tmp_path / "pool")})
    done = subprocess.run(["bash", str(_SCRIPT), "release"], env=env, capture_output=True, text=True, check=False)
    assert done.returncode != 0 and "CI_MEM_POOL_MB" in done.stderr
