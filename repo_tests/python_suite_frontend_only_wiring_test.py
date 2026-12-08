# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A frontend-only pull request runs the frontend guards INSTEAD of the shards, and the gate reads both (#22584).

The `python-suite` gate must never settle `skipped` or green when the work that stands for it did not run, so
the shards and the frontend-guards job are exclusive (each `if`), and the gate's `work-ok` accepts either one's success.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from repo_tests._ci_shards import ci_document

_GUARDS = "run-python-frontend-guards"


def _flat(expression: object) -> str:
    return " ".join(str(expression).split())


def test_the_shards_and_the_frontend_guards_are_exclusive():
    jobs = ci_document()["jobs"]
    assert "frontend_only != 'true'" in _flat(jobs["python-shard"]["if"])
    assert "frontend_only == 'true'" in _flat(jobs[_GUARDS]["if"])


def test_the_gate_waits_for_both_and_accepts_only_a_success_of_either():
    gate = ci_document()["jobs"]["python-suite"]
    assert {"python-shard", _GUARDS} <= set(gate["needs"])
    verdict = next(s for s in gate["steps"] if "gate-verdict" in s.get("uses", ""))
    work_ok = _flat(verdict["with"]["work-ok"])
    assert f"needs.{_GUARDS}.result == 'success'" in work_ok and "needs.python-shard.result == 'success'" in work_ok


def test_frontend_only_is_the_report_steps_output_and_the_step_passes_the_base_ref():
    changes = ci_document()["jobs"]["changes"]
    assert "steps.guard_subjects.outputs.frontend_only" in changes["outputs"]["frontend_only"]
    step = next(s for s in changes["steps"] if s.get("id") == "guard_subjects")
    assert "--base-ref" in step["run"] and "--github-output" in step["run"]


def test_the_frontend_guards_enforce_reach_staleness_before_pytest():
    called = ci_document()["jobs"][_GUARDS]["uses"]  # the reusable workflow ci.yml calls, never a literal path
    path = Path(__file__).resolve().parents[1] / called
    steps = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]["frontend-guards"]["steps"]
    runs = [str(s.get("run", "")) for s in steps]
    reach = next(i for i, r in enumerate(runs) if "pipeline-scripts/reach_audit_scope.py" in r)
    pytest_step = next(i for i, r in enumerate(runs) if "python -m pytest" in r)
    assert reach < pytest_step
