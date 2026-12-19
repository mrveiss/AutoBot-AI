# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The shared UI kit suite runs ordered and in 3 fixed shuffled orders, blocking, with durations (#22026)."""

from __future__ import annotations

import yaml
from repo_tests._paths import repo_root

_WF = repo_root() / ".github" / "workflows" / "_gate-frontend-test.yml"
_SCRIPT = repo_root() / "scripts" / "ci" / "kit_vitest_pass.sh"
_STEP = "Run shared UI kit tests"
#: the decision on #22026: three fixed seeds, so a failing order is replayable
_SEED_COUNT = 3


def _kit_step() -> dict:
    job = yaml.safe_load(_WF.read_text(encoding="utf-8"))["jobs"]["unit-tests"]
    return next(step for step in job["steps"] if step.get("name") == _STEP)


def test_the_kit_step_runs_an_ordered_pass_then_every_fixed_seed():
    step = _kit_step()
    seeds = step["env"]["KIT_SHUFFLE_SEEDS"].split()
    assert len(seeds) == _SEED_COUNT and len(set(seeds)) == _SEED_COUNT, seeds
    assert all(seed.isdigit() for seed in seeds), "a seed is a fixed number, never a per-run random value"
    run = step["run"]
    assert "kit_vitest_pass.sh ordered npm test --" in run, "each pass runs the package's own test script"
    assert run.index("kit_vitest_pass.sh ordered") < run.index("for seed in"), "the ordered pass runs first"
    assert 'read -ra seeds <<< "$KIT_SHUFFLE_SEEDS"' in step["run"]
    assert 'for seed in "${seeds[@]}"' in step["run"] and 'kit_vitest_pass.sh "$seed" npm test --' in step["run"]


def test_the_kit_step_blocks_on_a_failing_pass():
    step = _kit_step()
    assert not step.get("continue-on-error"), "a failing order is a defect to fix, never a soft signal"
    script = _SCRIPT.read_text(encoding="utf-8")
    assert "set -euo pipefail" in script
    assert "|| status=$?" in script, "vitest's own exit status is kept"
    assert script.rstrip().endswith('exit "$status"'), "the pass exits with vitest's status after printing durations"
    assert "|| true" not in script and "|| true" not in step["run"], "no pass may swallow a failure"


def test_each_pass_prints_its_seed_and_records_per_test_durations():
    script = _SCRIPT.read_text(encoding="utf-8")
    assert '--sequence.shuffle --sequence.seed="$label"' in script
    assert "--reporter=json" in script and '--outputFile.json="$out"' in script
    assert "kit vitest pass ${label}" in script, "the seed is printed so a failure can be replayed"
    assert "slowest" in script


def test_the_duration_reports_are_uploaded_with_the_unit_results():
    job = yaml.safe_load(_WF.read_text(encoding="utf-8"))["jobs"]["unit-tests"]
    upload = next(step for step in job["steps"] if step.get("name") == "Upload test results")
    assert "libs/autobot-ui/test-results/" in upload["with"]["path"]
