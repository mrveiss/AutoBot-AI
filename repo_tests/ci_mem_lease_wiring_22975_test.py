# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every heavy self-hosted job leases host memory before its work and releases it always (#22975)."""

from __future__ import annotations

import pytest
import yaml
from repo_tests._paths import repo_root

_WF = repo_root() / ".github" / "workflows"
_ACQUIRE = "Lease memory on the shared host (#22975)"
_RELEASE = "Release the memory lease (#22975)"
_SELF_HOSTED = "${{ runner.environment == 'self-hosted' }}"
_SETTINGS = ("CI_MEM_POOL_MB", "CI_MEM_LEASE_POLL_S", "CI_MEM_LEASE_TIMEOUT_S", "CI_MEM_LEASE_MAX_AGE_S")
#: (workflow, job, per-job MB variable, repository-variable default)
_HEAVY = [
    ("ci.yml", "python-shard", "CI_MEM_LEASE_SHARD_MB", "5120"),
    ("_python-frontend-guards.yml", "frontend-guards", "CI_MEM_LEASE_SHARD_MB", "5120"),
    ("_gate-frontend-test.yml", "unit-tests", "CI_MEM_LEASE_FRONTEND_MB", "7168"),
    ("_gate-codeql.yml", "analyze", "CI_MEM_LEASE_CODEQL_MB", "8192"),
]


def _job(workflow, name):
    doc = yaml.safe_load((_WF / workflow).read_text(encoding="utf-8"))
    return doc, doc["jobs"][name]


@pytest.mark.parametrize(("workflow", "name", "var", "default"), _HEAVY)
def test_heavy_job_acquires_first_and_releases_always(workflow, name, var, default):
    doc, job = _job(workflow, name)
    steps = job["steps"]
    names = [s.get("name") for s in steps]
    acquire = steps[names.index(_ACQUIRE)]
    release = steps[names.index(_RELEASE)]
    assert acquire["if"] == _SELF_HOSTED
    assert acquire["run"] == f'bash scripts/ci/mem_lease.sh acquire "${var}"'
    assert release["if"] == "${{ always() && runner.environment == 'self-hosted' }}"
    assert release["run"] == "bash scripts/ci/mem_lease.sh release"
    assert names.index(_ACQUIRE) < names.index(_RELEASE)
    assert names.index(_ACQUIRE) <= 1  # right after checkout, before any install or test
    env = {**(doc.get("env") or {}), **(job.get("env") or {})}
    assert env[var] == f"${{{{ vars.{var} || '{default}' }}}}"
    for setting in _SETTINGS:
        assert env[setting].startswith(f"${{{{ vars.{setting} || '")


def test_codeql_sizes_ram_after_the_lease():
    _, job = _job("_gate-codeql.yml", "analyze")
    names = [s.get("name") for s in job["steps"]]
    assert names.index(_ACQUIRE) < names.index("Size CodeQL to the runner's memory limit")
