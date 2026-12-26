# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``ci.yml`` read as data: the parsed document, the python-suite shard count (#19527), and the two readers the
workflow guards share (#23723).

The matrix list is the one definition of the count: the shard jobs read it
through ``strategy.job-total``. Every guard that needs the number asks here
instead of restating it, so changing the matrix cannot leave a test balancing
or checking a split CI no longer runs.

``job_needs`` and ``one_line`` used to be private copies in each guard that walks
the needs graph or compares a runner expression as text; they live here once.
"""

from __future__ import annotations

import yaml
from repo_tests._paths import repo_root

CI_WORKFLOW = repo_root() / ".github" / "workflows" / "ci.yml"


def ci_document() -> dict:
    """``ci.yml`` parsed."""
    return yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))


def python_shard_count() -> int:
    """How many shards the python-shard matrix actually runs."""
    jobs = ci_document()["jobs"]
    assert "python-shard" in jobs, "FIX THE SWEEP: no python-shard job in ci.yml"
    shards = jobs["python-shard"]["strategy"]["matrix"]["shard"]
    assert isinstance(shards, list) and shards, "python-shard matrix is not a non-empty list"
    return len(shards)


def job_needs(job: dict) -> list[str]:
    """A workflow job's direct ``needs`` as a new list: the workflow writes one name, a list, or nothing."""
    needs = job.get("needs") or []
    return [needs] if isinstance(needs, str) else list(needs)


def one_line(value: object) -> str:
    """Any YAML value as text with every whitespace run one space and the ends trimmed, so a folded expression, a
    label list and a runner-group mapping compare alike."""
    return " ".join(str(value).split())
