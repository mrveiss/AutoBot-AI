# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A stale restored durations entry is reported, never fatal (#22743).

Readers touch the cache entry on every pull request, so it is never evicted; if test-durations.yml
failed every week the splitters would run on stale timings forever. The stamp saved with the durations
dates the measurement, and `scripts/ci/durations_age.py` warns once it passes the rot floor. This file
keeps the three checks the retired #17313 guard made: the floor, the scheduled trigger, and valid shell.
"""

from __future__ import annotations

import re
import subprocess
import sys

import yaml
from repo_tests._paths import repo_root

ROOT = repo_root()
WORKFLOW = ROOT / ".github" / "workflows" / "test-durations.yml"
RESTORE = ROOT / ".github" / "actions" / "restore-test-durations" / "action.yml"
SCRIPT = ROOT / "scripts" / "ci" / "durations_age.py"
DAY = 86400
NOW = 2_000_000_000
URL = "https://example.invalid/runs/7"


def _load(path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _check_step() -> dict:
    steps = _load(WORKFLOW)["jobs"]["store-durations"]["steps"]
    return next(s for s in steps if s.get("id") == "durations-check")


def _run(tmp_path, restored: str, stamp: str | None, extra=()) -> subprocess.CompletedProcess:
    path = tmp_path / ".test_durations_stamp"
    if stamp is not None:
        path.write_text(stamp, encoding="utf-8")
    summary = tmp_path / "summary.md"
    cmd = [sys.executable, str(SCRIPT), "--stamp", str(path), "--restored", restored, "--now", str(NOW), *extra]
    env = {"GITHUB_STEP_SUMMARY": str(summary), "PATH": ""}
    return subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)


def _stamp(age_days: int) -> str:
    return f"measured_at={NOW - age_days * DAY}\nrun_url={URL}\n"


def test_the_rot_floor_is_ninety_days() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    assert re.search(r"^MAX_AGE_DAYS = 90$", text, re.MULTILINE), "the rot floor changed; update this pin on purpose"


def test_a_fresh_entry_is_silent(tmp_path) -> None:
    proc = _run(tmp_path, "true", _stamp(90))
    assert proc.returncode == 0 and proc.stdout == ""
    assert not (tmp_path / "summary.md").exists()


def test_an_entry_past_the_floor_warns_with_its_age_and_run_url(tmp_path) -> None:
    proc = _run(tmp_path, "true", _stamp(91))
    assert proc.returncode == 0, "a stale entry must never fail the step"
    assert proc.stdout.startswith("::warning::") and "91 days" in proc.stdout and URL in proc.stdout
    summary = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert "91 days" in summary and URL in summary


def test_a_restored_entry_without_a_stamp_warns_its_age_is_unknown(tmp_path) -> None:
    for stamp in (None, "garbage\n", "measured_at=soon\n", _stamp(-400)):  # _stamp(-400): a stamp from the future
        proc = _run(tmp_path, "true", stamp)
        assert proc.returncode == 0
        assert "::warning::" in proc.stdout and "age is unknown" in proc.stdout


def test_a_cache_miss_is_silent_even_with_a_stale_stamp_file(tmp_path) -> None:
    proc = _run(tmp_path, "false", _stamp(400))
    assert proc.returncode == 0 and proc.stdout == ""


def test_the_restore_action_runs_the_age_check_after_the_restore() -> None:
    steps = _load(RESTORE)["runs"]["steps"]
    uses = [i for i, s in enumerate(steps) if str(s.get("uses", "")).startswith("actions/cache/restore@")]
    ages = [i for i, s in enumerate(steps) if "durations_age.py" in str(s.get("run", ""))]
    assert uses and ages and uses[0] < ages[0], "the age check must follow the restore"
    assert "--stamp .test_durations_stamp" in steps[ages[0]]["run"]
    assert SCRIPT.is_file()


def test_the_measuring_workflow_runs_on_the_schedule_and_by_hand() -> None:
    doc = _load(WORKFLOW)
    triggers = doc.get("on", doc.get(True))
    assert triggers["schedule"] and all("cron" in entry for entry in triggers["schedule"])
    assert "workflow_dispatch" in triggers


def test_the_save_and_check_do_not_exclude_the_schedule_event() -> None:
    steps = _load(WORKFLOW)["jobs"]["store-durations"]["steps"]
    for step in (s for s in steps if s.get("id") == "durations-check" or "cache/save@" in str(s.get("uses", ""))):
        assert "event_name" not in str(step.get("if", "")), f"{step.get('name')} filters on the event"


def test_the_check_step_stamps_the_measurement_with_the_run_url() -> None:
    run = _check_step()["run"]
    assert "measured_at=$(date -u +%s)" in run and "> .test_durations_stamp" in run
    assert "actions/runs/${{ github.run_id }}" in run


def test_the_durations_check_script_is_valid_shell() -> None:
    """Everything else here reads the workflow as data; only `bash -n` sees a broken heredoc or quote."""
    script = re.sub(r"\$\{\{.*?\}\}", "EXPR", _check_step()["run"])
    proc = subprocess.run(["bash", "-n"], input=script, text=True, capture_output=True, check=False)
    assert proc.returncode == 0, f"the durations-check script is not valid shell:\n{proc.stderr}"
