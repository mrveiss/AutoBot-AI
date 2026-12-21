# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""ci.yml wires the python-suite evidence checks, and the roots they judge are the suite's (#22910).

The floor, the whole-file check and the skip allowlist (``pipeline-scripts/suite_evidence.py``) only mean
something if every shard writes the junit file and its meta, the aggregate judges the union, and the gate's
verdict reads that judgement. This reads the workflow, never runs it.
"""

from __future__ import annotations

import configparser
from typing import Any

import pytest
import suite_evidence
import yaml
from repo_tests._paths import repo_root

_ROOT = repo_root()
_CI = _ROOT / ".github" / "workflows" / "ci.yml"


@pytest.fixture(scope="module")
def jobs() -> dict[str, Any]:
    return yaml.safe_load(_CI.read_text(encoding="utf-8"))["jobs"]


def _step(job: dict[str, Any], prefix: str) -> dict[str, Any]:
    return next(s for s in job["steps"] if str(s.get("name", "")).startswith(prefix))


def test_every_guard_root_is_a_pytest_testpath_and_a_root_of_the_shard_invocation(jobs) -> None:
    parser = configparser.ConfigParser(inline_comment_prefixes=("#",))
    parser.read(_ROOT / "pytest.ini", encoding="utf-8")
    declared = {line.strip() for line in parser.get("pytest", "testpaths").splitlines() if line.strip()}
    run = _step(jobs["python-shard"], "Run unit tests")["run"]
    invocation = run.split("python -m pytest", 1)[1].split("-n ", 1)[0]
    # #23551: the roots are the `targets=(...)` array the invocation expands, so read the array too
    assert '"${targets[@]}"' in invocation, "the shard's pytest invocation no longer runs the targets array"
    invocation += next(line for line in run.splitlines() if line.lstrip().startswith("targets=("))
    for root in suite_evidence.GUARD_ROOTS:
        assert root in declared, f"{root} is not a pytest.ini testpath"
        assert root in invocation, f"{root} is not a root of the shard's pytest invocation"
        assert (_ROOT / root).is_dir()


def test_the_shard_writes_the_junit_file_the_evidence_reads(jobs) -> None:
    run = _step(jobs["python-shard"], "Run unit tests")["run"]
    assert "junit_family=xunit1" in run and "python-suite-evidence/junit.xml" in run


def test_each_shard_records_its_meta_and_uploads_both_files(jobs) -> None:
    steps = jobs["python-shard"]["steps"]
    meta = _step(jobs["python-shard"], "Record this shard's evidence")
    assert "suite_evidence.py meta" in meta["run"] and "python-suite-evidence/shard-meta.json" in meta["run"]
    upload = _step(jobs["python-shard"], "Upload this shard's evidence")
    assert upload["with"]["path"].endswith("python-suite-evidence") and upload["with"]["if-no-files-found"] == "error"
    assert steps.index(meta) < steps.index(upload)


def test_the_aggregate_judges_the_union_and_the_verdict_reads_it(jobs) -> None:
    gate = jobs["python-suite"]
    judge = _step(gate, "Judge the shards' evidence")
    assert "suite_evidence.py check" in judge["run"] and judge["id"] == "evidence"
    assert judge.get("continue-on-error") is True, "the gate must still publish a verdict when the evidence is red"
    verdict = next(s for s in gate["steps"] if str(s.get("uses", "")).endswith("gate-verdict"))
    assert "steps.evidence.outcome == 'success'" in verdict["with"]["work-ok"]


def test_the_aggregate_checks_out_what_the_evidence_script_needs(jobs) -> None:
    checkout = next(s for s in jobs["python-suite"]["steps"] if str(s.get("uses", "")).startswith("actions/checkout"))
    assert "pipeline-scripts" in checkout["with"]["sparse-checkout"]


def test_the_dedicated_steps_the_allowlist_leans_on_fail_on_a_skip(jobs) -> None:
    for name in ("Run the real-ChromaDB tests in their own session", "Run the git-history guards with full history"):
        step = _step(jobs["python-shard"], name)
        assert step["if"] == "matrix.shard == 1" and "grep -q SKIPPED" in step["run"], name


def test_the_history_step_runs_exactly_the_tests_the_allowlist_says_skip_in_a_shard(jobs) -> None:
    """#23520: the dedicated step names the two skipping tests; whole files would re-run every other test twice."""
    run = _step(jobs["python-shard"], "Run the git-history guards with full history")["run"]
    nodes = {
        "scripts/lint_conventions_test.py::test_every_sha_exemption_names_a_commit_that_exists",
        "repo_tests/python_filter_covers_its_guards_test.py::test_the_ceiling_may_not_rise_above_the_base_revision",
    }
    assert all(node in run for node in nodes)
    assert "pytest scripts/lint_conventions_test.py repo_tests" not in run
    for node in nodes:
        path, name = node.split("::")
        assert f"def {name}(" in (repo_root() / path).read_text(encoding="utf-8"), node
