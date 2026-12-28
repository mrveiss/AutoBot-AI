# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#21329: a saturation skip warns by default, but AUTOBOT_PREPUSH_STRICT_TIMEOUT=1 makes it fail the push."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from repo_tests._machine_slot_hook import fake_load, hook_functions

_ENV_DROP = ("CI", "AUTOBOT_MACHINE_SLOT_HELD", "AUTOBOT_PREPUSH_STRICT_TIMEOUT", "AUTOBOT_PREPUSH_ALLOW_TIMEOUT")
_TAIL = "machine_slot_wait; machine_slot_wait; machine_slot_skipped && echo SKIPPED; echo EXIT_CODE=$EXIT_CODE"


def _saturated_start(tmp_path: Path, **extra: str) -> subprocess.CompletedProcess:
    """The hook's queue on a machine already over the load ceiling; EXIT_CODE starts at 0 as in the hook."""
    env = {k: v for k, v in os.environ.items() if k not in _ENV_DROP}
    env.update(AUTOBOT_MACHINE_SLOT_DIR=str(tmp_path), AUTOBOT_MACHINE_SLOT_MAX_LOAD="14")
    env.update(AUTOBOT_MACHINE_SLOT_LOADAVG=str(fake_load(tmp_path / "hot", "23")), **extra)
    script = 'log() { echo "$*"; }; warn() { echo "$*"; }; EXIT_CODE=0\n' + hook_functions() + f"\n{_TAIL}\n"
    return subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=60, check=False)


def test_strict_mode_blocks_a_push_whose_heavy_stages_were_skipped_for_saturation(tmp_path: Path) -> None:
    done = _saturated_start(tmp_path, AUTOBOT_PREPUSH_STRICT_TIMEOUT="1")
    assert "SKIPPED" in done.stdout and "EXIT_CODE=1" in done.stdout, done.stdout
    assert "AUTOBOT_PREPUSH_STRICT_TIMEOUT=1 forbids an unverified push (#21329)" in done.stderr, done.stderr
    assert done.stderr.count("forbids an unverified push") == 1, done.stderr


def test_the_default_mode_does_not_block_a_saturation_skip(tmp_path: Path) -> None:
    done = _saturated_start(tmp_path)
    assert "SKIPPED" in done.stdout and "EXIT_CODE=0" in done.stdout, done.stdout
    assert "forbids an unverified push" not in done.stderr, done.stderr


def test_allow_timeout_accepts_the_unverified_push_even_under_strict(tmp_path: Path) -> None:
    done = _saturated_start(tmp_path, AUTOBOT_PREPUSH_STRICT_TIMEOUT="1", AUTOBOT_PREPUSH_ALLOW_TIMEOUT="1")
    assert "SKIPPED" in done.stdout and "EXIT_CODE=0" in done.stdout, done.stdout
