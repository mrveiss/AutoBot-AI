# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A transient GitHub error does not turn a cancelled gate into a failed check (#20067).

A gate whose upstream was cancelled force-cancels its own run. On a 502 that call died under `set -e`
and the gate read as failed, though no test had. This runs the shipped step against a fake `gh`.
"""

from __future__ import annotations

import os
import subprocess

import yaml
from repo_tests._paths import repo_root

_ACTION = repo_root() / ".github" / "actions" / "cancel-run-on-cancelled-upstream" / "action.yml"


def _cancel_script() -> str:
    """The action's `run:` block: the one step with a script, whatever setup steps (setup-gh, #22975) precede it."""
    steps = yaml.safe_load(_ACTION.read_text(encoding="utf-8"))["runs"]["steps"]
    (script,) = [s["run"] for s in steps if "run" in s]
    return script


def _run(tmp_path, gh_fails: int, results: str = "cancelled success") -> subprocess.CompletedProcess:
    script = _cancel_script()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    count = tmp_path / "count"
    calls = tmp_path / "calls"
    gh = bin_dir / "gh"
    gh.write_text(
        f"""#!/bin/bash
echo "$*" >> {calls}
n=$(cat {count} 2>/dev/null || echo 0); echo $((n + 1)) > {count}
if [ "$n" -lt {gh_fails} ]; then echo "gh: Server Error (HTTP 502)" >&2; exit 1; fi
""",
        encoding="utf-8",
    )
    gh.chmod(0o755)
    sleeper = bin_dir / "sleep"
    sleeper.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    sleeper.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "RESULTS": results,
        "WAIT_SECONDS": "0",
        "REPO": "o/r",
        "RUN_ID": "1",
        "GITHUB_WORKSPACE": str(repo_root()),
    }
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, cwd=tmp_path, check=False)


def _force_cancels(tmp_path) -> int:
    return (tmp_path / "calls").read_text(encoding="utf-8").count("force-cancel")


def test_a_transient_error_is_retried_until_the_cancel_is_sent(tmp_path) -> None:
    result = _run(tmp_path, gh_fails=2)
    assert _force_cancels(tmp_path) == 1, result.stdout + result.stderr
    assert "timed out" not in result.stdout, "a retry warning was read as a timed-out job"
    assert "did not stop this job" in result.stdout, "the fake cancel stops nothing, so it must reach the wait"


def test_github_staying_down_still_fails_closed_without_cancelling(tmp_path) -> None:
    result = _run(tmp_path, gh_fails=100)
    assert result.returncode != 0
    assert _force_cancels(tmp_path) == 0
    assert "attempt 4/5 of 'gh' failed" in result.stderr


def test_contrast_no_cancelled_upstream_touches_nothing(tmp_path) -> None:
    result = _run(tmp_path, gh_fails=0, results="success success")
    assert result.returncode == 0 and not (tmp_path / "calls").exists()


# Fake `gh api` annotation read: without `--paginate` only page 1 comes back, with it every page, as the real CLI does.
_PAGED_READ = """
    cat {d}/annotations_page1
    case "$*" in *--paginate*) cat {d}/annotations_page2 2>/dev/null || true ;; esac"""


def _run_with_jobs(
    tmp_path, jobs: list[dict], annotation: str | list[str], annotations_fail: bool = False
) -> subprocess.CompletedProcess:
    """Run the step against a fake `gh` that serves a jobs listing and one check-run annotation (#17764)."""
    import json

    script = _cancel_script()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (tmp_path / "jobs.json").write_text(json.dumps({"jobs": jobs}), encoding="utf-8")
    pages = [annotation] if isinstance(annotation, str) else annotation
    for i, page in enumerate(pages, 1):
        (tmp_path / f"annotations_page{i}").write_text(page + "\n", encoding="utf-8")
    fail = 'echo "gh: Server Error (HTTP 502)" >&2; exit 1'
    read = fail if annotations_fail else _PAGED_READ.format(d=tmp_path)
    gh = bin_dir / "gh"
    gh.write_text(
        f"""#!/bin/bash
echo "$*" >> {tmp_path}/calls
case "$*" in
  *annotations*) {read} ;;
  *"/jobs?"*) cat {tmp_path}/jobs.json ;;
esac
""",
        encoding="utf-8",
    )
    gh.chmod(0o755)
    (bin_dir / "sleep").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (bin_dir / "sleep").chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "RESULTS": "cancelled success"}
    env.update({"WAIT_SECONDS": "0", "REPO": "o/r", "RUN_ID": "1"})
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, cwd=tmp_path, check=False)


def test_a_job_that_hit_its_timeout_fails_the_gate_and_does_not_cancel_the_run(tmp_path) -> None:
    """The jobs API reports a timed-out job as `cancelled`; its annotation is what tells it apart (#17764)."""
    jobs = [{"id": 7, "name": "run-precommit / Pre-commit Configuration", "conclusion": "cancelled"}]
    note = "The job running on runner X has exceeded the maximum execution time of 30 minutes."
    result = _run_with_jobs(tmp_path, jobs, note)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "timed out" in result.stdout and "Pre-commit Configuration" in result.stdout
    assert "force-cancel" not in (tmp_path / "calls").read_text(encoding="utf-8")


def test_a_job_cancelled_from_outside_still_cancels_the_run(tmp_path) -> None:
    jobs = [{"id": 7, "name": "python-shard", "conclusion": "cancelled"}]
    result = _run_with_jobs(tmp_path, jobs, "The run was canceled by @someone.")
    assert "force-cancel" in (tmp_path / "calls").read_text(encoding="utf-8"), result.stdout + result.stderr
    assert "timed out" not in result.stdout


def test_a_timeout_note_on_a_later_annotation_page_still_fails_the_gate(tmp_path) -> None:
    """The endpoint returns 30 notes a page; a timeout note on page 2 must not read as an outside cancel (#22542)."""
    jobs = [{"id": 7, "name": "run-precommit / Pre-commit Configuration", "conclusion": "cancelled"}]
    note = "The job running on runner X has exceeded the maximum execution time of 30 minutes."
    result = _run_with_jobs(tmp_path, jobs, ["earlier annotation on page one", note])
    assert result.returncode == 1, result.stdout + result.stderr
    assert "timed out" in result.stdout and "Pre-commit Configuration" in result.stdout
    assert "force-cancel" not in (tmp_path / "calls").read_text(encoding="utf-8")


def _callers_without_checks_read(doc: dict) -> tuple[list[str], list[str]]:
    """(every job that calls the cancel action, those of them that cannot read check annotations)."""
    callers = [
        (name, job)
        for name, job in doc["jobs"].items()
        if any("cancel-run-on-cancelled-upstream" in str(s.get("uses", "")) for s in job.get("steps", []))
    ]
    bad = [name for name, job in callers if (job.get("permissions") or {}).get("checks") != "read"]
    return [name for name, _ in callers], bad


def _synthetic_workflow(checks: str | None) -> dict:
    perms = {"checks": checks} if checks else {}
    step = {"uses": "./.github/actions/cancel-run-on-cancelled-upstream"}
    return {"jobs": {"gate": {"permissions": perms, "steps": [step]}, "other": {"steps": [{"run": "true"}]}}}


def test_the_permission_detector_fires_on_an_unpermitted_caller_and_not_on_a_permitted_one() -> None:
    assert _callers_without_checks_read(_synthetic_workflow(None)) == (["gate"], ["gate"])
    assert _callers_without_checks_read(_synthetic_workflow("write")) == (["gate"], ["gate"])
    assert _callers_without_checks_read(_synthetic_workflow("read")) == (["gate"], [])


def test_every_caller_of_the_cancel_action_may_read_check_annotations() -> None:
    doc = yaml.safe_load((repo_root() / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    callers, bad = _callers_without_checks_read(doc)
    assert len(callers) >= 9, "the scan no longer finds the gates that use the cancel action"
    assert not bad, f"{bad} cannot read job timeout annotations"


def test_a_failed_annotation_read_fails_the_gate_red_and_does_not_cancel_the_run(tmp_path) -> None:
    """An unreadable annotation cannot tell a timeout from an outside cancel, so the gate must fail closed (#22542)."""
    jobs = [{"id": 7, "name": "run-precommit / Pre-commit Configuration", "conclusion": "cancelled"}]
    result = _run_with_jobs(tmp_path, jobs, "", annotations_fail=True)
    assert result.returncode != 0, result.stdout + result.stderr
    assert "attempt 4/5 of 'gh' failed" in result.stderr
    assert "force-cancel" not in (tmp_path / "calls").read_text(encoding="utf-8")
    assert "did not stop this job" not in result.stdout
