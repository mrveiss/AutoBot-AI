# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""scripts/ci/mem_lease.sh, driven against a temp pool directory (#22975).

One pool of CI_MEM_POOL_MB is shared by every runner on the host; a lease is admitted only while the sum of
all leases fits. The tests use a 1000 MB pool, a 1 s poll and a short timeout, and never touch a real home.
Ledger rows: `lease <runner> <MB> <epoch> <owner> <run>/<job>` and `waiting <runner> <MB> <epoch> <owner>`.
Owners are checked against a fake PROC_ROOT, so a dead owner is simulated by a missing /proc entry.
"""

from __future__ import annotations

import os
import subprocess  # nosec B404  # fixed argv, no shell
import time
from pathlib import Path

_SCRIPT = Path(__file__).with_name("mem_lease.sh")
_POOL_MB = 1000


def _env(tmp_path, runner, timeout_s=3, max_age_s=4200, job="job", proc=None):
    return {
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
        "PROC_ROOT": str(proc or tmp_path / "proc"),
    }


def _run(tmp_path, command, runner="r1", **kwargs):
    env = _env(tmp_path, runner, **kwargs)
    return subprocess.run(["bash", str(_SCRIPT), *command], env=env, capture_output=True, text=True, check=False)


def _spawn(tmp_path, command, runner, timeout_s=30):
    return subprocess.Popen(  # nosec B603  # fixed argv
        ["bash", str(_SCRIPT), *command],
        env=_env(tmp_path, runner, timeout_s=timeout_s),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _ledger(tmp_path) -> list[list[str]]:
    path = tmp_path / "pool" / "ledger"
    if not path.exists():
        return []
    return [line.split() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _seed(tmp_path, lines) -> None:
    (tmp_path / "pool").mkdir(exist_ok=True)
    (tmp_path / "pool" / "ledger").write_text("".join(f"{x}\n" for x in lines), encoding="utf-8")


def _live_owner(tmp_path, pid=4321, start=555) -> str:
    """A fake /proc entry whose start time matches the owner token, so the owner counts as alive."""
    d = tmp_path / "proc" / str(pid)
    d.mkdir(parents=True, exist_ok=True)
    (d / "stat").write_text(f"{pid} (Runner.Worker) S 1 " + " ".join(["0"] * 17) + f" {start}\n", encoding="utf-8")
    return f"{pid}:{start}"


def _now() -> int:
    return int(time.time())


def test_acquire_within_the_pool_records_the_lease_and_exports_it(tmp_path):
    done = _run(tmp_path, ["acquire", "600"])
    assert done.returncode == 0, done.stderr
    assert "::notice::" in done.stdout
    (row,) = _ledger(tmp_path)
    assert row[:3] == ["lease", "r1", "600"] and row[5] == "42/job"
    assert "CI_MEM_LEASED_MB=600" in (tmp_path / "github_env").read_text(encoding="utf-8")


def test_two_runners_share_the_pool_up_to_its_size(tmp_path):
    assert _run(tmp_path, ["acquire", "600"], runner="r1").returncode == 0
    assert _run(tmp_path, ["acquire", "400"], runner="r2").returncode == 0
    assert sorted(r[1] for r in _ledger(tmp_path)) == ["r1", "r2"]


def test_runner_names_with_spaces_stay_one_field(tmp_path):
    assert _run(tmp_path, ["acquire", "100"], runner="sidepiece 1").returncode == 0
    (row,) = _ledger(tmp_path)
    assert row[1] == "sidepiece%201" and len(row) == 6


def test_a_full_pool_blocks_then_times_out_with_an_error(tmp_path):
    owner = _live_owner(tmp_path)
    _seed(tmp_path, [f"lease r1 600 {_now()} {owner} 7/job"])
    started = time.monotonic()
    blocked = _run(tmp_path, ["acquire", "500"], runner="r2", timeout_s=2)
    assert blocked.returncode != 0
    assert "::error::" in blocked.stderr
    assert time.monotonic() - started >= 2
    assert [r[:2] for r in _ledger(tmp_path)] == [["lease", "r1"]]  # the timed-out waiter row is gone


def test_a_start_just_before_a_second_boundary_still_waits_the_whole_timeout(tmp_path):
    """#23053: whole-second epochs truncated the start down and gave up up to one poll early (1.06 s of a 2 s timeout).

    The fixed script passes this every time: the clock starts before the spawn. It reproduces the old early exit only
    when the script's own start lands past the next second boundary, which a start in the last 5% of a second makes
    likely but cannot guarantee, so it is a regression check, not a proof.
    """
    owner = _live_owner(tmp_path)
    _seed(tmp_path, [f"lease r1 600 {_now()} {owner} 7/job"])
    while not 0.95 <= time.time() % 1 < 0.99:  # the last 5% of a second: the case that truncated a whole second away
        time.sleep(0.01)
    started = time.monotonic()
    blocked = _run(tmp_path, ["acquire", "500"], runner="r2", timeout_s=2)
    assert blocked.returncode != 0
    assert time.monotonic() - started >= 2


def test_a_runner_name_matches_only_itself(tmp_path):
    """#23053: `.` survives encoding; as a grep pattern `r.1` also matched `rx1` and dropped its lease."""
    owner = _live_owner(tmp_path)
    _seed(tmp_path, [f"lease rx1 300 {_now()} {owner} 7/job", f"lease r.1 300 {_now()} {owner} 8/job"])
    assert _run(tmp_path, ["release"], runner="r.1").returncode == 0
    assert [r[:2] for r in _ledger(tmp_path)] == [["lease", "rx1"]]


def test_runner_names_equal_as_numbers_stay_different_names(tmp_path):
    """#23053: awk compared `01` and `1` as numbers; the release of `1` must keep the lease of `01`."""
    owner = _live_owner(tmp_path)
    _seed(tmp_path, [f"lease 01 300 {_now()} {owner} 7/job", f"lease 1 300 {_now()} {owner} 8/job"])
    assert _run(tmp_path, ["release"], runner="1").returncode == 0
    assert [r[:2] for r in _ledger(tmp_path)] == [["lease", "01"]]


def test_a_blocked_acquire_proceeds_once_room_is_released(tmp_path):
    owner = _live_owner(tmp_path)
    _seed(tmp_path, [f"lease r1 600 {_now()} {owner} 7/job"])
    waiter = _spawn(tmp_path, ["acquire", "500"], "r2")
    time.sleep(1.5)
    assert waiter.poll() is None
    assert _run(tmp_path, ["release"], runner="r1").returncode == 0
    assert waiter.wait(timeout=15) == 0
    assert [r[:2] for r in _ledger(tmp_path)] == [["lease", "r2"]]


def test_waiters_are_admitted_in_arrival_order(tmp_path):
    owner = _live_owner(tmp_path)
    _seed(tmp_path, [f"lease r1 600 {_now()} {owner} 7/job"])
    big = _spawn(tmp_path, ["acquire", "500"], "r2")
    time.sleep(1.5)
    small = _spawn(tmp_path, ["acquire", "300"], "r3")  # fits right now, but r2 queued first
    time.sleep(2.5)
    assert big.poll() is None and small.poll() is None
    assert [r[:2] for r in _ledger(tmp_path) if r[0] == "waiting"] == [["waiting", "r2"], ["waiting", "r3"]]
    assert _run(tmp_path, ["release"], runner="r1").returncode == 0
    assert big.wait(timeout=15) == 0 and small.wait(timeout=15) == 0
    assert [r[1] for r in _ledger(tmp_path)] == ["r2", "r3"]


def test_a_lease_larger_than_the_pool_fails_at_once(tmp_path):
    done = _run(tmp_path, ["acquire", str(_POOL_MB + 1)])
    assert done.returncode != 0 and "::error::" in done.stderr


def test_same_runner_acquire_replaces_its_old_lease(tmp_path):
    owner = _live_owner(tmp_path)
    _seed(tmp_path, [f"lease r1 900 {_now()} {owner} 7/crashed", f"lease r2 50 {_now()} {owner} 8/other"])
    assert _run(tmp_path, ["acquire", "900"], runner="r1").returncode == 0
    rows = {r[1]: r for r in _ledger(tmp_path)}
    assert rows["r1"][2] == "900" and rows["r1"][5] == "42/job" and rows["r2"][2] == "50"
    assert len(_ledger(tmp_path)) == 2


def test_stale_leases_are_reaped_by_age(tmp_path):
    _seed(tmp_path, [f"lease old 900 {_now() - 500} - 7/stuck"])
    done = _run(tmp_path, ["acquire", "900"], runner="r1", max_age_s=100)
    assert done.returncode == 0, done.stderr
    assert [r[1] for r in _ledger(tmp_path)] == ["r1"]


def test_a_fresh_lease_with_a_live_owner_is_not_reaped(tmp_path):
    _seed(tmp_path, [f"lease old 900 {_now()} {_live_owner(tmp_path)} 7/live"])
    assert _run(tmp_path, ["acquire", "900"], runner="r1", timeout_s=1).returncode != 0


def test_a_lease_whose_owner_process_is_gone_is_reaped_at_once(tmp_path):
    (tmp_path / "proc").mkdir()
    _seed(tmp_path, [f"lease dead 900 {_now()} 99999:555 7/crashed"])
    done = _run(tmp_path, ["acquire", "900"], runner="r1")
    assert done.returncode == 0, done.stderr
    assert [r[1] for r in _ledger(tmp_path)] == ["r1"]


def test_a_reused_pid_with_a_different_start_time_is_a_dead_owner(tmp_path):
    _live_owner(tmp_path, pid=4321, start=999)
    _seed(tmp_path, [f"lease dead 900 {_now()} 4321:555 7/crashed"])
    assert _run(tmp_path, ["acquire", "900"], runner="r1").returncode == 0
    assert [r[1] for r in _ledger(tmp_path)] == ["r1"]


def test_a_dead_waiter_does_not_block_the_queue(tmp_path):
    (tmp_path / "proc").mkdir()
    _seed(tmp_path, [f"waiting ghost 900 {_now() - 5} 99999:555"])
    assert _run(tmp_path, ["acquire", "900"], runner="r1").returncode == 0


def test_an_acquire_records_the_runner_worker_as_owner(tmp_path):
    # the script's ancestor named CI_MEM_OWNER_COMM is the owner; here that is the test's own interpreter
    comm = Path(f"/proc/{os.getpid()}/comm").read_text(encoding="utf-8").strip()
    env = {**_env(tmp_path, "r1", proc=Path("/proc")), "CI_MEM_OWNER_COMM": comm}
    done = subprocess.run(
        ["bash", str(_SCRIPT), "acquire", "100"], env=env, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    assert _ledger(tmp_path)[0][4].startswith(f"{os.getpid()}:")


def test_release_drops_only_this_runner_and_is_idempotent(tmp_path):
    assert _run(tmp_path, ["acquire", "300"], runner="r1").returncode == 0
    assert _run(tmp_path, ["acquire", "300"], runner="r2").returncode == 0
    for _ in range(2):
        assert _run(tmp_path, ["release"], runner="r1").returncode == 0
    assert [r[1] for r in _ledger(tmp_path)] == ["r2"]


def test_release_with_no_pool_at_all_succeeds(tmp_path):
    assert _run(tmp_path, ["release"]).returncode == 0


def test_a_ledger_write_failure_is_loud(tmp_path):
    (tmp_path / "pool" / "ledger.tmp").mkdir(parents=True)  # the temp file cannot be created
    done = _run(tmp_path, ["acquire", "100"])
    assert done.returncode == 3
    assert "::error::cannot write the memory ledger" in done.stderr
    assert not (tmp_path / "pool" / "ledger").exists()


def test_settings_are_required_not_defaulted(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("CI_MEM_")}
    env.update({"RUNNER_NAME": "r1", "CI_MEM_POOL_DIR": str(tmp_path / "pool")})
    done = subprocess.run(["bash", str(_SCRIPT), "release"], env=env, capture_output=True, text=True, check=False)
    assert done.returncode != 0 and "CI_MEM_POOL_MB" in done.stderr
