# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Wiring of the nightly full suite on main and of the stack run's name (#23643)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml
from repo_tests._paths import repo_root
from repo_tests._ratchet_base import BASE_SHA_ENV, base_commit

from autobot_shared.isolated_git import git, isolated_git_env, make_repo

ROOT = repo_root()
WORKFLOWS = ROOT / ".github" / "workflows"
VERDICT = ROOT / ".github" / "actions" / "gate-verdict" / "verdict.sh"


def _load(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


CI = _load("ci.yml")
NIGHTLY = _load("scheduled-nightly-suite.yml")


def _triggers(doc: dict) -> dict:
    return doc.get("on") or doc[True]  # YAML 1.1 reads a bare `on` as True


def test_the_nightly_is_scheduled_and_calls_ci_unselected() -> None:
    assert all("cron" in entry for entry in _triggers(NIGHTLY)["schedule"])
    suite = NIGHTLY["jobs"]["suite"]
    assert suite["uses"] == "./.github/workflows/ci.yml"
    assert suite["if"] == "${{ github.ref == 'refs/heads/main' }}", "only main has a nightly's ratchet base"
    assert suite["with"] == {"nightly": True}
    assert _triggers(CI)["workflow_call"]["inputs"]["nightly"]["type"] == "boolean"
    assert "secrets" not in suite
    assert "nightly" not in _triggers(CI)["workflow_dispatch"]["inputs"]


def _declared(path: Path) -> list:
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    found = [doc.get("permissions")]
    for job in doc["jobs"].values():
        found.append(job.get("permissions"))
        if str(job.get("uses", "")).startswith("./"):
            found += _declared(ROOT / job["uses"])
    return [block for block in found if block]


def test_the_caller_grants_every_permission_ci_and_its_bodies_declare() -> None:
    granted = NIGHTLY["jobs"]["suite"]["permissions"]
    rank = {"none": 0, "read": 1, "write": 2}
    for block in _declared(WORKFLOWS / "ci.yml"):
        for scope, level in block.items():
            assert rank[granted.get(scope, "none")] >= rank[level], f"{scope}: {level}"


def test_only_the_suite_and_what_it_needs_start_on_a_nightly() -> None:
    assert "inputs.nightly != true &&" in CI["jobs"]["changes"]["outputs"]["ready"]
    assert CI["jobs"]["changes"]["outputs"]["run_python_suite"].startswith("${{ inputs.nightly == true ||")
    for job in ("provision-packages", "python-shard"):
        assert "inputs.nightly == true" in CI["jobs"][job]["if"]
    assert CI["env"]["AUTOBOT_NIGHTLY"] == "${{ inputs.nightly == true }}"


def test_a_red_nightly_reports_on_main_only() -> None:
    report = NIGHTLY["jobs"]["report"]
    assert "needs.suite.result == 'failure'" in report["if"]
    assert "refs/heads/main" in report["if"]
    assert report["permissions"]["issues"] == "write"
    assert report["runs-on"] == "ubuntu-latest"  # never queued behind an offline pool
    shard_runs = [s.get("run", "") for s in CI["jobs"]["python-shard"]["steps"]]
    assert any("-q -rfEs" in run for run in shard_runs), "the reporter reads the FAILED/ERROR summary lines"
    assert report["steps"][-1]["run"] == "python3 pipeline-scripts/nightly_red_issue.py"
    assert report["steps"][-1]["env"]["PYTHONPATH"] == "."  # the script imports autobot_shared


@pytest.mark.parametrize("context, code", [("smoke-test", 0), ("python-suite", 1)])
def test_a_nightly_gate_passes_without_work_except_the_python_suite(context: str, code: int) -> None:
    env = {**os.environ, "AUTOBOT_NIGHTLY": "true", "GATE_CONTEXT": context, "GATE_CHANGES_RESULT": "success"}
    env.update(GATE_APPLIES="true", GATE_WORK_OK="false", GATE_EVENT="schedule")
    assert subprocess.run(["bash", str(VERDICT)], env=env, capture_output=True, check=False).returncode == code


def test_the_run_name_states_the_pull_requests_and_falls_back() -> None:
    name = CI["run-name"]
    assert "format('stack {0}: PRs {1}', github.ref_name, inputs.stack_prs)" in name
    assert "|| format('stack {0} @ {1}', github.ref_name, inputs.head_sha)" in name
    assert NIGHTLY["run-name"] == "nightly full suite @ ${{ github.sha }}"
    assert _triggers(CI)["workflow_dispatch"]["inputs"]["stack_prs"]["required"] is False


def _name_step() -> dict:
    return next(s for s in CI["jobs"]["live"]["steps"] if s.get("name", "").startswith("Name the pull requests"))


@pytest.mark.parametrize("value, ok", [("23621 23587", True), ("23621", True), ("1;id", False), ("$(id)", False)])
def test_the_pull_request_list_is_validated_and_never_inlined(tmp_path: Path, value: str, ok: bool) -> None:
    step = _name_step()
    assert "${{" not in step["run"]
    env = {**os.environ, "STACK_PRS": value, "GITHUB_STEP_SUMMARY": str(tmp_path / "summary")}
    run = subprocess.run(["bash", "-euo", "pipefail", "-c", step["run"]], env=env, capture_output=True, check=False)
    assert run.returncode == 0, "a cosmetic input never fails a stack"
    assert (tmp_path / "summary").exists() is ok
    assert (b"::warning::" in run.stdout) is not ok


def _ratchet_steps() -> list:
    jobs = (CI["jobs"]["short-check"], CI["jobs"]["python-shard"])
    return [s for job in jobs for s in job["steps"] if s.get("name", "").startswith("Ratchet base")]


@pytest.mark.parametrize("index", [0, 1])
def test_a_nightly_ratchets_against_the_parent_of_the_tested_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, index: int
) -> None:
    """A hand-dispatched nightly has no base input. The step exports none (#20825 bars ``HEAD^1`` from workflow
    code), and ``base_commit``, the rule's one home, reads the tested commit's parent for a nightly of main."""
    assert len(_ratchet_steps()) == 2
    make_repo(tmp_path)  # isolated config: a developer's commit signing or hooks never reach the fixture
    for message in ("one", "two"):
        git(tmp_path, "commit", "-q", "--allow-empty", "-m", message)
    parent = git(tmp_path, "rev-parse", "HEAD^1").stdout.strip()
    nightly = {"AUTOBOT_NIGHTLY": "true", "EVENT_BASE": "", "GITHUB_ENV": str(tmp_path / "env")}
    env = isolated_git_env({**os.environ, **nightly})
    script = _ratchet_steps()[index]["run"]
    subprocess.run(["bash", "-euo", "pipefail", "-c", script], cwd=tmp_path, env=env, check=True, capture_output=True)
    assert not (tmp_path / "env").exists(), "the step must not pick a nightly's base itself"
    dispatch = {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/main"}
    for name, value in {**dispatch, "AUTOBOT_NIGHTLY": "true", BASE_SHA_ENV: ""}.items():
        monkeypatch.setenv(name, value)
    assert base_commit(tmp_path) == parent


def test_the_stack_selection_is_given_the_closure_cap() -> None:
    step = next(s for s in CI["jobs"]["python-shard"]["steps"] if s.get("name", "").startswith("Select the stack"))
    assert step["env"]["TEST_SELECTION_MAX_CLOSURE"] == "${{ vars.TEST_SELECTION_MAX_CLOSURE }}"
