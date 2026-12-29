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

import pytest

_SCRIPT = Path(__file__).with_name("mem_lease.sh")
_POOL_MB = 1000


def _env(tmp_path, runner, timeout_s=3, max_age_s=4200, job="job", proc=None):
    # a runner service's own CI_HOST_* / CI_MEM_* settings must never leak into a case
    ambient = {k: v for k, v in os.environ.items() if not k.startswith(("CI_HOST_", "CI_MEM_"))}
    return {
        **ambient,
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


# --- per-host pool and lease (#23210): host.conf, then CI_HOST_* env, then the workflow value ---


def _host_run(tmp_path, command, conf=None, host_env=None, **kwargs):
    """Run the script with an optional host.conf text and CI_HOST_* variables (_env already drops ambient ones)."""
    if conf is not None:
        (tmp_path / "pool").mkdir(exist_ok=True)
        (tmp_path / "pool" / "host.conf").write_text(conf, encoding="utf-8")
    env = _env(tmp_path, "r1", **kwargs)
    env.update({"CI_MEM_LEASE_SHARD_MB": "600", "CI_MEM_LEASE_FRONTEND_MB": "700"})  # the workflow values
    env.update(host_env or {})
    return subprocess.run(["bash", str(_SCRIPT), *command], env=env, capture_output=True, text=True, check=False)


def _leased_mb(tmp_path) -> str:
    lines = (tmp_path / "github_env").read_text(encoding="utf-8").strip().splitlines()
    return lines[-1].split("=")[1]  # the newest export: a case may acquire more than once


def test_host_conf_pool_and_lease_win_over_env_and_the_workflow(tmp_path):
    conf = "CI_MEM_POOL_MB=4000\nCI_MEM_LEASE_SHARD_MB=1500\n"
    env = {"CI_HOST_MEM_POOL_MB": "2000", "CI_HOST_MEM_LEASE_SHARD_MB": "900"}
    done = _host_run(tmp_path, ["acquire", "CI_MEM_LEASE_SHARD_MB"], conf=conf, host_env=env)
    assert done.returncode == 0, done.stderr
    assert _ledger(tmp_path)[0][:3] == ["lease", "r1", "1500"]
    assert _leased_mb(tmp_path) == "1500"
    assert "1500 MB (host.conf)" in done.stdout and "pool of 4000 MB (host.conf)" in done.stdout


def test_host_env_wins_over_the_workflow_when_host_conf_is_absent(tmp_path):
    env = {"CI_HOST_MEM_POOL_MB": "3000", "CI_HOST_MEM_LEASE_SHARD_MB": "2500"}  # lease > the 1000 MB workflow pool
    done = _host_run(tmp_path, ["acquire", "CI_MEM_LEASE_SHARD_MB"], host_env=env)
    assert done.returncode == 0, done.stderr
    assert _leased_mb(tmp_path) == "2500"
    assert "2500 MB (host-env)" in done.stdout and "pool of 3000 MB (host-env)" in done.stdout


def test_with_no_host_setting_the_workflow_value_is_used(tmp_path):
    done = _host_run(tmp_path, ["acquire", "CI_MEM_LEASE_SHARD_MB"])
    assert done.returncode == 0, done.stderr
    assert _leased_mb(tmp_path) == "600"
    assert "600 MB (workflow)" in done.stdout and f"pool of {_POOL_MB} MB (workflow)" in done.stdout
    assert "::warning::" not in done.stderr


def test_malformed_host_conf_values_fall_through_with_a_warning(tmp_path):
    env = {"CI_HOST_MEM_LEASE_SHARD_MB": "700"}
    conf = "CI_MEM_POOL_MB=12x\nCI_MEM_LEASE_SHARD_MB=0\n"
    done = _host_run(tmp_path, ["acquire", "CI_MEM_LEASE_SHARD_MB"], conf=conf, host_env=env)
    assert done.returncode == 0, done.stderr
    assert "::warning::" in done.stderr and "CI_MEM_POOL_MB='12x'" in done.stderr and "host.conf" in done.stderr
    assert "CI_MEM_LEASE_SHARD_MB='0'" in done.stderr
    assert "700 MB (host-env)" in done.stdout  # the bad host.conf lease falls to the env value
    assert f"pool of {_POOL_MB} MB (workflow)" in done.stdout


def test_an_empty_host_conf_value_is_malformed_too(tmp_path):
    done = _host_run(tmp_path, ["acquire", "CI_MEM_LEASE_SHARD_MB"], conf="CI_MEM_LEASE_SHARD_MB=\n")
    assert done.returncode == 0, done.stderr
    assert "CI_MEM_LEASE_SHARD_MB=''" in done.stderr and "600 MB (workflow)" in done.stdout


def test_malformed_host_env_values_fall_through_with_a_warning(tmp_path):
    env = {"CI_HOST_MEM_POOL_MB": "lots", "CI_HOST_MEM_LEASE_SHARD_MB": ""}
    done = _host_run(tmp_path, ["acquire", "CI_MEM_LEASE_SHARD_MB"], host_env=env)
    assert done.returncode == 0, done.stderr
    assert "CI_HOST_MEM_POOL_MB='lots'" in done.stderr and "CI_HOST_MEM_LEASE_SHARD_MB=''" in done.stderr
    assert "600 MB (workflow)" in done.stdout and f"pool of {_POOL_MB} MB (workflow)" in done.stdout


def test_a_host_conf_lease_larger_than_the_resolved_pool_fails_with_the_pool_error(tmp_path):
    # only the lease is set on the host, so the pool stays the workflow's 1000 MB
    done = _host_run(tmp_path, ["acquire", "CI_MEM_LEASE_SHARD_MB"], conf="CI_MEM_LEASE_SHARD_MB=1500\n")
    assert done.returncode == 1
    assert f"::error::lease of 1500 MB exceeds the whole pool of {_POOL_MB} MB" in done.stderr
    assert _ledger(tmp_path) == []


def test_host_conf_is_read_not_sourced_and_ignores_other_lines(tmp_path):
    marker = tmp_path / "ran"
    conf = f"# a comment\n\nOTHER=9\n$(touch {marker})\nCI_MEM_POOL_MB=2500\n  CI_MEM_POOL_MB = 2000  \n"
    done = _host_run(tmp_path, ["acquire", "CI_MEM_LEASE_SHARD_MB"], conf=conf)
    assert done.returncode == 0, done.stderr
    assert not marker.exists()
    # the last line of a key wins, and it is the one with spaces around the key and the value: trimmed, then matched
    assert "pool of 2000 MB (host.conf)" in done.stdout


def test_the_timeout_error_names_the_pool_source(tmp_path):
    owner = _live_owner(tmp_path)
    _seed(tmp_path, [f"lease r9 600 {_now()} {owner} 7/job"])
    done = _host_run(tmp_path, ["acquire", "500"], conf="CI_MEM_POOL_MB=1000\n", timeout_s=1)
    assert done.returncode == 1
    assert "(pool 1000 MB from host.conf)" in done.stderr


def test_a_host_conf_shard_lease_never_changes_another_jobs_lease(tmp_path):
    conf = "CI_MEM_LEASE_SHARD_MB=900\nCI_MEM_LEASE_FRONTEND_MB=300\n"
    frontend = _host_run(tmp_path, ["acquire", "CI_MEM_LEASE_FRONTEND_MB"], conf=conf)
    assert frontend.returncode == 0, frontend.stderr
    assert _leased_mb(tmp_path) == "300" and "300 MB (host.conf)" in frontend.stdout
    shard = _host_run(tmp_path, ["acquire", "CI_MEM_LEASE_SHARD_MB"], conf=conf)
    assert _leased_mb(tmp_path) == "900" and "900 MB (host.conf)" in shard.stdout


def test_only_the_named_lease_key_in_host_conf_applies(tmp_path):
    done = _host_run(tmp_path, ["acquire", "CI_MEM_LEASE_FRONTEND_MB"], conf="CI_MEM_LEASE_SHARD_MB=900\n")
    assert done.returncode == 0, done.stderr
    assert _leased_mb(tmp_path) == "700" and "700 MB (workflow)" in done.stdout


def test_the_host_env_name_drops_the_ci_prefix(tmp_path):
    env = {"CI_HOST_MEM_LEASE_FRONTEND_MB": "400", "CI_HOST_MEM_LEASE_SHARD_MB": "800"}
    done = _host_run(tmp_path, ["acquire", "CI_MEM_LEASE_FRONTEND_MB"], host_env=env)
    assert _leased_mb(tmp_path) == "400" and "400 MB (host-env)" in done.stdout


@pytest.mark.parametrize(
    "name", ["CI_MEM_POOL_MB", "CI_MEM_LEASE_MB", "ci_mem_lease_shard_mb", "CI_MEM_LEASE_X_MB; ls", "abc", "0", "000"]
)
def test_a_bad_lease_name_is_a_usage_error(tmp_path, name):
    done = _host_run(tmp_path, ["acquire", name])
    assert done.returncode == 2 and "::error::" in done.stderr
    assert _ledger(tmp_path) == []


def test_a_literal_number_takes_no_host_override(tmp_path):
    done = _host_run(tmp_path, ["acquire", "250"], conf="CI_MEM_LEASE_SHARD_MB=900\n")
    assert done.returncode == 0, done.stderr
    assert _leased_mb(tmp_path) == "250" and "250 MB (literal)" in done.stdout


def test_a_named_lease_with_no_workflow_value_fails(tmp_path):
    done = _host_run(tmp_path, ["acquire", "CI_MEM_LEASE_CODEQL_MB"])
    assert done.returncode == 1 and "CI_MEM_LEASE_CODEQL_MB" in done.stderr


def test_leading_zeros_are_decimal_not_octal_in_host_conf(tmp_path):
    conf = "CI_MEM_POOL_MB=08192\nCI_MEM_LEASE_SHARD_MB=00512\n"
    done = _host_run(tmp_path, ["acquire", "CI_MEM_LEASE_SHARD_MB"], conf=conf)
    assert done.returncode == 0, done.stderr
    assert "512 MB (host.conf)" in done.stdout and "pool of 8192 MB (host.conf)" in done.stdout
    assert _leased_mb(tmp_path) == "512"
    assert _ledger(tmp_path)[0][2] == "512"


def test_leading_zeros_are_decimal_in_the_host_env_the_workflow_value_and_a_literal(tmp_path):
    env = {"CI_HOST_MEM_POOL_MB": "09000", "CI_MEM_LEASE_SHARD_MB": "0600"}
    done = _host_run(tmp_path, ["acquire", "CI_MEM_LEASE_SHARD_MB"], host_env=env)
    assert done.returncode == 0, done.stderr
    assert "600 MB (workflow)" in done.stdout and "pool of 9000 MB (host-env)" in done.stdout
    literal = _host_run(tmp_path, ["acquire", "0250"])
    assert _leased_mb(tmp_path) == "250" and "250 MB (literal)" in literal.stdout


@pytest.mark.parametrize(
    ("host_env", "named"),
    [
        ({"CI_MEM_POOL_MB": "abc"}, "CI_MEM_POOL_MB"),
        ({"CI_MEM_POOL_MB": "0"}, "CI_MEM_POOL_MB"),
        ({"CI_MEM_LEASE_SHARD_MB": "12x"}, "CI_MEM_LEASE_SHARD_MB"),
        ({"CI_MEM_LEASE_SHARD_MB": "0"}, "CI_MEM_LEASE_SHARD_MB"),
    ],
)
def test_a_malformed_workflow_value_is_an_error_since_nothing_is_left_to_fall_to(tmp_path, host_env, named):
    done = _host_run(tmp_path, ["acquire", "CI_MEM_LEASE_SHARD_MB"], host_env=host_env)
    assert done.returncode == 1
    assert f"::error::{named} is" in done.stderr
    assert _ledger(tmp_path) == []


@pytest.mark.parametrize(
    ("conf", "pool_note", "warns"),
    [
        ("CI_MEM_POOL_MB=2000\r\nCI_MEM_LEASE_SHARD_MB=300\r\n", "pool of 2000 MB (host.conf)", False),
        ("CI_MEM_POOL_MB=2000", "pool of 2000 MB (host.conf)", False),
        ("CI_MEM_POOL_MB==5\n", f"pool of {_POOL_MB} MB (workflow)", True),
        ('CI_MEM_POOL_MB="2000"\n', f"pool of {_POOL_MB} MB (workflow)", True),
        ("CI_MEM_POOL_MB=02000\n", "pool of 2000 MB (host.conf)", False),
    ],
    ids=["crlf", "no-trailing-newline", "double-equals", "quoted-value", "leading-zeros"],
)
def test_host_conf_parse_cases(tmp_path, conf, pool_note, warns):
    done = _host_run(tmp_path, ["acquire", "CI_MEM_LEASE_SHARD_MB"], conf=conf)
    assert done.returncode == 0, done.stderr
    assert pool_note in done.stdout
    assert ("::warning::ignoring malformed CI_MEM_POOL_MB" in done.stderr) is warns


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")
def test_an_unreadable_host_conf_warns_and_falls_through(tmp_path):
    (tmp_path / "pool").mkdir()
    (tmp_path / "pool" / "host.conf").write_text("CI_MEM_POOL_MB=2000\n", encoding="utf-8")
    (tmp_path / "pool" / "host.conf").chmod(0)
    done = _host_run(tmp_path, ["acquire", "CI_MEM_LEASE_SHARD_MB"])
    assert done.returncode == 0, done.stderr
    assert "cannot be read" in done.stderr and f"pool of {_POOL_MB} MB (workflow)" in done.stdout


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


def _set_use(tmp_path, anon_mb):
    mib = 1024 * 1024
    stat = tmp_path / "cg" / "runner.service" / "memory.stat"
    rows = f"anon {anon_mb * mib}\nfile {5000 * mib}\nshmem {100 * mib}\n"
    stat.with_suffix(".new").write_text(rows, encoding="utf-8")
    stat.with_suffix(".new").replace(stat)


def _peak_run(env, *command):
    return subprocess.run(["bash", str(_SCRIPT), *command], env=env, capture_output=True, text=True, check=False)


def _wait_for_peak(env, value):
    peak = Path(env["RUNNER_TEMP"]) / "mem-peak"
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if peak.read_text(encoding="utf-8").strip() == value:
            return
        time.sleep(0.05)
    raise AssertionError(f"the sampler never recorded {value} MB")


def test_the_release_reports_the_highest_use_not_the_last(tmp_path):
    env = _peak_env(tmp_path)
    assert _peak_run(env, "acquire", "900").returncode == 0
    _wait_for_peak(env, "800")
    _set_use(tmp_path, 750)
    _wait_for_peak(env, "850")
    _set_use(tmp_path, 10)
    done = _peak_run(env, "release")
    assert done.returncode == 0, done.stderr
    assert "highest sampled memory use 850 MB of the 900 MB leased" in done.stdout
    assert not (Path(env["RUNNER_TEMP"]) / "mem-peak").exists()
    assert _ledger(tmp_path) == []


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
