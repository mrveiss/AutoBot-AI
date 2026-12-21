# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#20518: heavy local work queues for a machine-wide slot, and the gate can record a pass."""

from __future__ import annotations

import fcntl
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest
from repo_tests._machine_slot_hook import fake_load, hook_functions
from repo_tests._paths import repo_root

_ROOT = repo_root()
_HOOK = (_ROOT / "tools/git-hooks/pre-push").read_text(encoding="utf-8")
_ENV_DROP = ("CI", "AUTOBOT_MACHINE_SLOT_HELD")


def _env(slots: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in _ENV_DROP}
    loadavg = fake_load(slots / "loadavg")
    env.update(AUTOBOT_MACHINE_SLOT_DIR=str(slots), AUTOBOT_MACHINE_SLOTS="1", AUTOBOT_MACHINE_SLOT_POLL="0.1")
    env.update(AUTOBOT_MACHINE_SLOT_LOADAVG=str(loadavg))
    return env


def _bash_waiter(slots: Path) -> subprocess.Popen:
    fn = hook_functions()
    script = f'log() {{ echo "$*"; }}; warn() {{ echo "$*"; }}\n{fn}\nmachine_slot_wait; echo GOT\n'
    return subprocess.Popen(["bash", "-c", script], env=_env(slots), stdout=subprocess.PIPE, text=True)


def _python_waiter(slots: Path) -> subprocess.Popen:
    code = "from repo_tests.machine_slot import acquire; acquire(); print('GOT')"
    return subprocess.Popen([sys.executable, "-c", code], env=_env(slots), cwd=_ROOT, stdout=subprocess.PIPE, text=True)


@pytest.mark.parametrize("start", [_bash_waiter, _python_waiter], ids=["hook", "python"])
def test_over_the_limit_queues_until_a_slot_frees(start, tmp_path: Path) -> None:
    held = os.open(tmp_path / "slot-1", os.O_CREAT | os.O_WRONLY, 0o600)
    fcntl.flock(held, fcntl.LOCK_EX)
    waiter = start(tmp_path)
    try:
        time.sleep(1.5)
        assert waiter.poll() is None, "it ran over the limit instead of queueing"
    finally:
        os.close(held)
    out, _ = waiter.communicate(timeout=30)
    assert "GOT" in out and waiter.returncode == 0


@pytest.mark.parametrize("start", [_bash_waiter, _python_waiter], ids=["hook", "python"])
def test_contrast_a_free_slot_does_not_wait(start, tmp_path: Path) -> None:
    out, _ = start(tmp_path).communicate(timeout=30)
    assert "GOT" in out


def test_one_slot_per_push_taken_before_any_stage_and_the_cache_rechecked() -> None:
    assert re.search(r"^stage_begin\(\) \{\n  machine_slot_wait\n", _HOOK, re.MULTILINE)
    assert _HOOK.count("machine_slot_wait\n") == 1
    stages = set(re.findall(r'stage_begin "([^"]+)"', _HOOK))
    assert stages and set(re.findall(r'! stage_cached "([^"]+)"', _HOOK)) == stages


def test_a_queued_push_prints_while_it_waits_and_names_the_holder(tmp_path: Path) -> None:
    (tmp_path / "slot-1").write_text("4242 pre-push issue-9-x\n", encoding="utf-8")
    held = os.open(tmp_path / "slot-1", os.O_WRONLY)
    fcntl.flock(held, fcntl.LOCK_EX)
    env = {**_env(tmp_path), "AUTOBOT_MACHINE_SLOT_REPORT": "1"}
    fn = hook_functions()
    script = f'log() {{ echo "$*"; }}; warn() {{ echo "$*"; }}\n{fn}\nmachine_slot_wait; echo GOT\n'
    waiter = subprocess.Popen(["bash", "-c", script], env=env, stdout=subprocess.PIPE, text=True)
    time.sleep(1.5)
    os.close(held)
    out, _ = waiter.communicate(timeout=30)
    assert "queued" in out and "4242 pre-push issue-9-x" in out and "GOT" in out
    assert "pre-push" in (tmp_path / "slot-1").read_text(encoding="utf-8")


def test_a_wall_clock_step_back_never_reports_a_negative_wait(tmp_path: Path) -> None:
    """#21905: bash SECONDS follows the wall clock; a step back made the hook log "waited -1s"."""
    (tmp_path / "slot-1").write_text("4242 pre-push issue-9-x\n", encoding="utf-8")
    held = os.open(tmp_path / "slot-1", os.O_WRONLY)
    fcntl.flock(held, fcntl.LOCK_EX)
    # An unreadable uptime file forces the SECONDS fallback, the only clock a step back can reach.
    env = {
        **_env(tmp_path),
        "AUTOBOT_MACHINE_SLOT_REPORT": "0",
        "AUTOBOT_MACHINE_SLOT_UPTIME": str(tmp_path / "no-uptime"),
    }
    # Every log line rewinds SECONDS by 10: the clock stepping back while the push is queued.
    script = f'log() {{ echo "$*"; SECONDS=$((SECONDS - 10)); }}; warn() {{ echo "$*"; }}\n{hook_functions()}\nmachine_slot_wait; echo GOT\n'
    waiter = subprocess.Popen(["bash", "-c", script], env=env, stdout=subprocess.PIPE, text=True)
    time.sleep(1.0)
    os.close(held)
    out, _ = waiter.communicate(timeout=30)
    assert "waited" in out and "GOT" in out
    assert not re.search(r"(waited|queued) -\d", out), out


def _capped_wait(env: dict) -> subprocess.CompletedProcess:
    """The hook's own queue, then a second wait and the verdict a stage subshell reads (#21329)."""
    tail = "machine_slot_wait; machine_slot_wait; machine_slot_skipped && echo SKIPPED; echo GOT"
    script = f'log() {{ echo "$*"; }}; warn() {{ echo "$*"; }}\n{hook_functions()}\n{tail}\n'
    return subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=60, check=False)


def test_a_capped_wait_for_a_held_slot_skips_the_stages_and_does_not_block(tmp_path: Path) -> None:
    """#21329: the cap is reached -> ONE saturation line, the stages are marked skipped, and the exit is 0."""
    held = os.open(tmp_path / "slot-1", os.O_CREAT | os.O_WRONLY, 0o600)
    fcntl.flock(held, fcntl.LOCK_EX)
    try:
        done = _capped_wait({**_env(tmp_path), "AUTOBOT_PREPUSH_SLOT_MAX_WAIT": "1"})
    finally:
        os.close(held)
    assert done.returncode == 0 and "SKIPPED" in done.stdout and "GOT" in done.stdout, done.stdout
    assert done.stdout.count("machine saturated") == 1, done.stdout
    assert "heavy pre-push stages skipped; CI is the gate (#21329)" in done.stdout
    assert "all machine slots held / waited" in done.stdout


def test_a_machine_saturated_at_start_skips_at_once_under_the_default_cap(tmp_path: Path) -> None:
    """#21329: no AUTOBOT_PREPUSH_SLOT_MAX_WAIT override: the first check already sees the load, so no 120 s idle."""
    env = {**_env(tmp_path), "AUTOBOT_MACHINE_SLOT_MAX_LOAD": "14"}
    env.pop("AUTOBOT_PREPUSH_SLOT_MAX_WAIT", None)
    env["AUTOBOT_MACHINE_SLOT_LOADAVG"] = str(fake_load(tmp_path / "hot", "23"))
    done = _capped_wait(env)
    assert done.returncode == 0 and "SKIPPED" in done.stdout, done.stdout
    assert "machine saturated (load 23 >= 14 / waited 0s)" in done.stdout, done.stdout


def test_a_non_numeric_cap_falls_back_to_a_bounded_wait(tmp_path: Path) -> None:
    """#21329: a bad cap means 120, never unbounded; the fake uptime jumps past it so the test stays fast."""
    held = os.open(tmp_path / "slot-1", os.O_CREAT | os.O_WRONLY, 0o600)
    fcntl.flock(held, fcntl.LOCK_EX)
    uptime = tmp_path / "uptime"
    uptime.write_text("1000.00 0.00\n", encoding="utf-8")
    env = {**_env(tmp_path), "AUTOBOT_PREPUSH_SLOT_MAX_WAIT": "abc", "AUTOBOT_MACHINE_SLOT_UPTIME": str(uptime)}
    script = f'log() {{ echo "$*"; echo "2000.00 0.00" > "{uptime}"; }}; warn() {{ echo "$*"; }}\n{hook_functions()}\n'
    script += "machine_slot_wait; machine_slot_skipped && echo SKIPPED; echo GOT\n"
    try:
        done = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=30, check=False)
    finally:
        os.close(held)
    assert "SKIPPED" in done.stdout and "GOT" in done.stdout, done.stdout
    assert "all machine slots held / waited 1000s" in done.stdout, done.stdout


def test_all_slots_held_below_the_load_ceiling_waits_until_the_cap(tmp_path: Path) -> None:
    """#21329: only a load already over the ceiling skips at once; a held slot still waits for the cap."""
    held = os.open(tmp_path / "slot-1", os.O_CREAT | os.O_WRONLY, 0o600)
    fcntl.flock(held, fcntl.LOCK_EX)
    try:
        done = _capped_wait({**_env(tmp_path), "AUTOBOT_PREPUSH_SLOT_MAX_WAIT": "1"})
    finally:
        os.close(held)
    # The cap counts whole uptime seconds, so wall time is not the measure: an at-once skip reports "waited 0s".
    assert "waited 0s" not in done.stdout, "it skipped at once instead of waiting for the cap"
    assert "SKIPPED" in done.stdout and "all machine slots held" in done.stdout, done.stdout


def test_an_unsaturated_machine_is_never_skipped(tmp_path: Path) -> None:
    done = _capped_wait({**_env(tmp_path), "AUTOBOT_PREPUSH_SLOT_MAX_WAIT": "0"})
    assert "GOT" in done.stdout and "SKIPPED" not in done.stdout and "saturated" not in done.stdout, done.stdout


def test_every_stage_subshell_honours_the_skip_and_exits_unclean() -> None:
    """exit 3 = ran, not clean: never recorded as a pass, never a failure."""
    skips = re.findall(r"^\s*! machine_slot_skipped \|\| exit 3", _HOOK, re.MULTILINE)
    assert len(skips) == len(set(re.findall(r'stage_begin "([^"]+)"', _HOOK))) == 5


def test_the_hook_and_python_build_the_same_default_path(tmp_path: Path) -> None:
    env = {k: v for k, v in os.environ.items() if k not in _ENV_DROP + ("AUTOBOT_MACHINE_SLOT_DIR",)}
    env.update(XDG_RUNTIME_DIR=str(tmp_path), PATH=os.environ["PATH"])
    env["AUTOBOT_MACHINE_SLOT_LOADAVG"] = str(fake_load(tmp_path.with_name(tmp_path.name + "-load")))
    code = "from repo_tests.machine_slot import _slot_paths; print(_slot_paths()[0].parent)"
    python = subprocess.run(
        [sys.executable, "-c", code], env=env, cwd=_ROOT, capture_output=True, text=True, check=True
    )
    fn = hook_functions()
    bash = subprocess.run(
        ["bash", "-c", f'log() {{ :; }}; warn() {{ :; }}\n{fn}\nmachine_slot_wait; ls -d "$XDG_RUNTIME_DIR"/*'],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert bash.stdout.strip() == python.stdout.strip()


def test_the_cache_key_follows_the_base() -> None:
    assert re.search(r'fast_key=\$\(stage_key "fast guards[^\n]*rev-parse -q --verify origin/main', _HOOK)


def test_the_floor_check_imports_with_the_paths_pytest_uses() -> None:
    """Without these paths 14 guard modules failed to import and no pass was ever recorded."""
    sys.path.insert(0, str(_ROOT / "scripts"))
    import repin_reach_floors  # noqa: PLC0415

    roots = repin_reach_floors.import_roots()
    assert (_ROOT / "libs/autobot-sdk-python/autobot_sdk").is_dir() and "libs/autobot-sdk-python" in roots
    assert (_ROOT / "autobot-backend/config").is_dir() and "autobot-backend" in roots
    assert "sys.path[1:1]" in (_ROOT / "scripts/repin_reach_floors.py").read_text(encoding="utf-8")
