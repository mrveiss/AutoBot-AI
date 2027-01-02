# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every heavy self-hosted job leases host memory before its work and releases it always (#22975)."""

from __future__ import annotations

import re

import pytest
import yaml
from repo_tests._paths import repo_root
from repo_tests.ci_sidepiece_every_job_22975_test import WORKFLOW_REACH

_WF = repo_root() / ".github" / "workflows"
_ACQUIRE = "Lease memory on the shared host (#22975)"
_RELEASE = "Release the memory lease (#22975)"
_SELF_HOSTED = "${{ runner.environment == 'self-hosted' }}"
_SETTINGS = (
    "CI_MEM_POOL_MB",
    "CI_MEM_LEASE_POLL_S",
    "CI_MEM_LEASE_TIMEOUT_S",
    "CI_MEM_LEASE_MAX_AGE_S",
    "CI_MEM_PEAK_POLL_S",
)
#: the longest a job may wait for a lease (CI_MEM_LEASE_TIMEOUT_S default, minutes); the job budget adds it to the work bound
_WAIT_MIN = 60
#: (workflow, job, per-job MB variable, repository-variable default, work bound in minutes)
#: python, javascript-typescript, actions: the most legs the CodeQL matrix can have
_LANGUAGES = 3
#: CI_MEM_LEASE_MAX_AGE_S default: the longest heavy job's timeout (frontend-guards, 60 work + 60 wait minutes)
_MAX_AGE_S = 7200
#: the default before #23053, kept only as the contrast that 7200 had to replace
_RETIRED_MAX_AGE_S = 4200
_HEAVY = [
    ("ci.yml", "python-shard", "CI_MEM_LEASE_SHARD_MB", "5120", 35),
    ("_python-frontend-guards.yml", "frontend-guards", "CI_MEM_LEASE_SHARD_MB", "5120", 60),
    ("_gate-frontend-test.yml", "unit-tests", "CI_MEM_LEASE_FRONTEND_MB", "7168", 30),
    ("_gate-codeql.yml", "analyze", "CI_MEM_LEASE_CODEQL_MB", "8192", 30),
]


def _job(workflow, name):
    doc = yaml.safe_load((_WF / workflow).read_text(encoding="utf-8"))
    return doc, doc["jobs"][name]


@pytest.mark.parametrize(("workflow", "name", "var", "default", "work_min"), _HEAVY)
def test_heavy_job_acquires_first_and_releases_always(workflow, name, var, default, work_min):
    doc, job = _job(workflow, name)
    steps = job["steps"]
    names = [s.get("name") for s in steps]
    acquire = steps[names.index(_ACQUIRE)]
    release = steps[names.index(_RELEASE)]
    assert acquire["if"] == _SELF_HOSTED
    assert acquire["run"] == f"bash scripts/ci/mem_lease.sh acquire {var}"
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


@pytest.mark.parametrize(("workflow", "name", "var", "default", "work_min"), _HEAVY)
def test_waiting_for_a_lease_does_not_spend_the_work_budget(workflow, name, var, default, work_min):
    doc, job = _job(workflow, name)
    env = {**(doc.get("env") or {}), **(job.get("env") or {})}
    assert env["CI_MEM_LEASE_TIMEOUT_S"] == "${{ vars.CI_MEM_LEASE_TIMEOUT_S || '3600' }}"
    assert env["CI_MEM_LEASE_MAX_AGE_S"] == f"${{{{ vars.CI_MEM_LEASE_MAX_AGE_S || '{_MAX_AGE_S}' }}}}"
    assert job["timeout-minutes"] == work_min + _WAIT_MIN
    names = [s.get("name") for s in job["steps"]]
    after = job["steps"][names.index(_ACQUIRE) + 1 :]
    for step in after:
        if step.get("name") != _RELEASE:
            assert step["timeout-minutes"] == work_min, step.get("name") or step.get("uses")


def test_no_lease_is_age_reaped_while_its_job_can_still_run():
    """#23053: lease age counts from admission, and only the job timeout bounds the time after it; a smaller max age
    would reap a running job's lease (the per-step bounds do not bound their sum)."""
    longest_s = max(_job(workflow, name)[1]["timeout-minutes"] * 60 for workflow, name, *_ in _HEAVY)
    assert _MAX_AGE_S >= longest_s
    assert _RETIRED_MAX_AGE_S < longest_s  # contrast: the 4200 default this replaced would reap frontend-guards


def _lease_acquirers():
    """Every (workflow, job) whose steps run ``mem_lease.sh acquire``, read from the workflow files themselves.

    The files come from the declared ``ci-sidepiece-every-job-workflows`` reach, whose floor fails an empty read."""
    found = set()
    for path in WORKFLOW_REACH.examined(repo_root()):
        jobs = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("jobs") or {}
        for name, job in jobs.items():
            if any("mem_lease.sh acquire" in str(s.get("run", "")) for s in (job or {}).get("steps") or []):
                found.add((path.name, name))
    return found


def test_every_lease_acquirer_is_a_listed_heavy_job():
    """A job that leases but is missing from _HEAVY escapes the max-age and budget checks above (#23053).

    A new acquirer, or one dropped from a workflow, fails the equality."""
    assert _lease_acquirers() == {(workflow, name) for workflow, name, *_ in _HEAVY}


def test_codeql_legs_run_one_at_a_time():
    _, job = _job("_gate-codeql.yml", "analyze")
    assert job["strategy"]["max-parallel"] == 1


def test_ceiling_waits_for_the_serial_codeql_bound():
    """max-parallel 1 makes CodeQL take languages x leg budget; the ceiling's wait must cover it, or it fails red on a slow run."""
    _, analyze = _job("_gate-codeql.yml", "analyze")
    _, ceiling = _job("_gate-code-quality.yml", "codeql-ceiling")
    step = next(s for s in ceiling["steps"] if "check_codeql_alert_ceiling.sh" in s.get("run", ""))
    wait_s = int(step["env"]["CODEQL_WAIT_S"])
    serial_s = _LANGUAGES * analyze["timeout-minutes"] * 60
    assert analyze["strategy"]["max-parallel"] == 1
    assert wait_s >= serial_s
    assert ceiling["timeout-minutes"] * 60 > wait_s
    # the long poll must not hold a pooled runner: the ceiling runs hosted
    assert ceiling["runs-on"] == "ubuntu-latest"


def test_vitest_workers_come_from_the_lease():
    _, job = _job("_gate-frontend-test.yml", "unit-tests")
    steps = {s.get("name"): s for s in job["steps"]}
    size = steps["Size the vitest workers to the lease (#22975)"]
    assert size["if"] == _SELF_HOSTED and size["id"] == "budget"
    assert size["env"]["CI_WORKER_MB"] == "${{ env.CI_FRONTEND_WORKER_MB }}"
    unit = steps["Run unit tests with coverage"]
    assert unit["env"]["VITEST_WORKERS"] == "${{ steps.budget.outputs.workers }}"
    assert "--maxWorkers" in unit["run"]


def _default_mb(value):
    """The `|| 'N'` default of a `${{ vars.X || 'N' }}` workflow expression."""
    return int(re.search(r"\|\|\s*'(\d+)'", value).group(1))


def test_vitest_fork_budget_gives_parallelism_and_caps_heap_23520():
    """One fork per 7168 MB lease ran the suite past its 30 min step bound; the budget is a vitest-sized fork, heap capped below it."""
    _, job = _job("_gate-frontend-test.yml", "unit-tests")
    env = job["env"]
    worker_mb, heap_mb = _default_mb(env["CI_FRONTEND_WORKER_MB"]), _default_mb(env["CI_FRONTEND_WORKER_HEAP_MB"])
    lease_mb, reserve_mb = _default_mb(env["CI_MEM_LEASE_FRONTEND_MB"]), _default_mb(env["CI_MEMORY_RESERVE_MB"])
    assert (lease_mb - reserve_mb) // worker_mb >= 4
    assert heap_mb < worker_mb
    unit = next(s for s in job["steps"] if s.get("name") == "Run unit tests with coverage")
    assert unit["env"]["VITEST_WORKER_HEAP_MB"] == "${{ env.CI_FRONTEND_WORKER_HEAP_MB }}"
    config = (repo_root() / "autobot-frontend" / "vitest.config.ts").read_text(encoding="utf-8")
    assert "VITEST_WORKER_HEAP_MB" in config and "--max-old-space-size" in config
