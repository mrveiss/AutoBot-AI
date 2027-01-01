# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Synthetic shard output for the python-suite evidence guards (#21359, #22910).

``pipeline-scripts/suite_evidence.py`` judges what each python-suite shard wrote: its ``shard-meta.json`` and
its ``junit.xml``. The guards beside this file build that output here, in the shapes pytest's own writer
produces (``junit_family=xunit1``), so each verdict is exercised without running a suite.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import suite_evidence
from repo_tests._paths import repo_root

ROOT = repo_root()
RUNNER_DIR = "/runner/work/repo/repo"
EVIDENCE = suite_evidence
SKIP_FILE = "repo_tests/ansible_free_form_args_20693_test.py"
SKIP_REASON = "could not import 'ansible.parsing.splitter': No module named 'ansible.parsing'"


def case(file: str, name: str, *, child: str = "") -> str:
    """A test function's testcase as ``junit_family=xunit1`` writes it (classname, name, file, line, time)."""
    module = file[:-3].replace("/", ".")
    head = f'<testcase classname="{module}" name="{name}" file="{file}" line="12" time="0.001">'
    return f"{head}{child}</testcase>"


def passing(file: str, count: int) -> list[str]:
    return [case(file, f"test_{i}") for i in range(count)]


def failing(file: str, name: str) -> str:
    return case(file, name, child='<failure message="AssertionError: too big&#10;second line">trace</failure>')


def skipped(file: str, name: str, reason: str) -> str:
    """A call-time skip as ``append_skipped`` writes it: the reason in ``message``, ``path:line: reason`` as text."""
    child = f'<skipped type="pytest.skip" message="{reason}">{RUNNER_DIR}/{file}:14: {reason}</skipped>'
    return case(file, name, child=child)


def shard_artifact(number: int, splits: int, rows: list[str], **meta: Any) -> dict[str, Any]:
    """One shard's artifact: its meta and a junit file made of *rows*."""
    base = {"shard": number, "splits": splits, "floor": 1, "required_files": []}
    junit = f'<testsuites><testsuite name="x">{"".join(rows)}</testsuite></testsuites>'
    return {"meta": {**base, **meta}, "junit": junit}


def write_shards(tmp_path: Path, shards: list[dict[str, Any]]) -> Path:
    for item in shards:
        folder = tmp_path / f"python-suite-evidence-{item['meta']['shard']}"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "shard-meta.json").write_text(json.dumps(item["meta"]), encoding="utf-8")
        (folder / "junit.xml").write_text(item["junit"], encoding="utf-8")
    return tmp_path


def evidence_verdict(tmp_path: Path, shards: list[dict[str, Any]], splits: int = 0) -> dict[str, Any]:
    """The evidence verdict for *shards* (``splits`` 0: the count the shards themselves report)."""
    return suite_evidence.evaluate_suite_evidence(write_shards(tmp_path, shards), splits)
