# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A frontend-only pull request runs the frontend guards INSTEAD of the shards, and the gate reads both (#22584).

The `python-suite` gate must never settle `skipped` or green when the work that stands for it did not run, so
the shards and the frontend-guards job are exclusive, and each branch of the gate's `work-ok` needs its own job.
"""

from __future__ import annotations

import re

from repo_tests._ci_shards import ci_document

_GUARDS = "run-python-frontend-guards"


def _flat(expression: object) -> str:
    return " ".join(str(expression).split())


def test_the_shards_and_the_frontend_guards_are_exclusive():
    jobs = ci_document()["jobs"]
    assert "frontend_only != 'true'" in _flat(jobs["python-shard"]["if"])
    assert "frontend_only == 'true'" in _flat(jobs[_GUARDS]["if"])
    assert "run_python_suite == 'true'" in _flat(jobs[_GUARDS]["if"])


def test_the_gate_waits_for_both_and_pairs_each_verdict_with_its_job():
    gate = ci_document()["jobs"]["python-suite"]
    assert {"python-shard", _GUARDS} <= set(gate["needs"])
    verdict = next(s for s in gate["steps"] if "gate-verdict" in s.get("uses", ""))
    work_ok = _flat(verdict["with"]["work-ok"])
    assert re.search(rf"frontend_only == 'true' && needs\.{_GUARDS}\.result == 'success'", work_ok)
    assert re.search(r"frontend_only != 'true' && needs\.python-shard\.result == 'success'", work_ok)


def test_frontend_only_is_false_unless_the_report_step_said_true_on_a_pr_into_main():
    expression = _flat(ci_document()["jobs"]["changes"]["outputs"]["frontend_only"])
    for needle in ("is-pr == 'true'", "base-ref == 'main'", "guard_subjects.outputs.frontend_only == 'true'"):
        assert needle in expression
