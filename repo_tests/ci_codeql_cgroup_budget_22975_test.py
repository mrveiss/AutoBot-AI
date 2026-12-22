# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""CodeQL is sized to the runner's cgroup memory limit, not host memory (#22975, run 48428267793)."""

from __future__ import annotations

import os
import subprocess

import yaml
from repo_tests._paths import repo_root

_SCRIPT = repo_root() / "scripts" / "ci" / "cgroup_memory_budget.sh"
_WORKFLOW = repo_root() / ".github" / "workflows" / "_gate-codeql.yml"
_MIB = 1024 * 1024


def _budget(tmp_path, cgroup_path, limits, reserve=1000, meminfo_kb=8 * 1024 * 1024, worker_mb=None, leased_mb=None):
    proc = tmp_path / "proc"
    (proc / "self").mkdir(parents=True)
    (proc / "self" / "cgroup").write_text(f"0::{cgroup_path}\n", encoding="utf-8")
    (proc / "meminfo").write_text(f"MemAvailable: {meminfo_kb} kB\n", encoding="utf-8")
    root = tmp_path / "cg"
    root.mkdir()
    for rel, value in limits.items():
        d = root / rel.strip("/")
        d.mkdir(parents=True, exist_ok=True)
        (d / "memory.max").write_text(f"{value}\n", encoding="utf-8")
    out = tmp_path / "out"
    env = {
        **os.environ,
        "CGROUP_ROOT": str(root),
        "PROC_ROOT": str(proc),
        "CI_MEMORY_RESERVE_MB": str(reserve),
        "CI_THREADS": "4",
        "GITHUB_OUTPUT": str(out),
    }
    # A shard job holds a memory lease and exports CI_MEM_LEASED_MB; it would override the cgroup limit under test.
    env.pop("CI_WORKER_MB", None)
    env.pop("CI_MEM_LEASED_MB", None)
    if leased_mb:
        env["CI_MEM_LEASED_MB"] = str(leased_mb)
    if worker_mb:
        env["CI_WORKER_MB"] = str(worker_mb)
    subprocess.run(["bash", str(_SCRIPT)], check=True, env=env, capture_output=True)
    return dict(line.split("=") for line in out.read_text(encoding="utf-8").split())


def test_unlimited_child_uses_finite_parent(tmp_path):
    got = _budget(
        tmp_path,
        "/system.slice/runner.service/job",
        {"system.slice/runner.service/job": "max", "system.slice/runner.service": 6 * 1024 * _MIB},
    )
    assert got == {"ram": str(6 * 1024 - 1000), "threads": "4"}


def test_tightest_limit_wins(tmp_path):
    got = _budget(tmp_path, "/a/b", {"a/b": 2048 * _MIB, "a": 6144 * _MIB})
    assert got["ram"] == "1048"


def test_no_finite_limit_uses_memavailable(tmp_path):
    got = _budget(tmp_path, "/a/b", {"a/b": "max", "a": "max"}, meminfo_kb=4096 * 1024)
    assert got["ram"] == "3096"


def test_workflow_passes_budget_to_init_and_analyze():
    doc = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))
    assert "CI_MEMORY_RESERVE_MB" in doc["env"]
    steps = doc["jobs"]["analyze"]["steps"]
    budget = next(s for s in steps if s.get("id") == "budget")
    assert budget["if"] == "${{ runner.environment == 'self-hosted' }}"
    assert "cgroup_memory_budget.sh" in budget["run"]
    for kind in ("init", "analyze"):
        step = next(s for s in steps if f"codeql-action/{kind}@" in s.get("uses", ""))
        assert step["with"]["ram"] == "${{ steps.budget.outputs.ram }}"
        assert step["with"]["threads"] == "${{ steps.budget.outputs.threads }}"


_POOL_WORKFLOWS = (
    (".github/workflows/ci.yml", "python-shard"),
    (".github/workflows/_python-frontend-guards.yml", "frontend-guards"),
)


def test_pool_pytest_worker_count_comes_from_the_budget_step():
    """#22975: `-n auto` started 12 workers in a 6 GiB cgroup and the kernel OOM-killed a 3.5 GB one."""
    for rel, job_id in _POOL_WORKFLOWS:
        job = yaml.safe_load((repo_root() / rel).read_text(encoding="utf-8"))["jobs"][job_id]
        assert int(job["env"]["PYTEST_WORKER_MB"]) > 0 and "CI_MEMORY_RESERVE_MB" in job["env"], rel
        steps = job["steps"]
        budget = next(s for s in steps if s.get("id") == "budget")
        assert budget["if"] == "${{ runner.environment == 'self-hosted' }}", rel
        assert budget["env"]["CI_WORKER_MB"] == "${{ env.PYTEST_WORKER_MB }}", rel
        runs = [s for s in steps if "-m pytest" in s.get("run", "") and "--dist loadscope" in s["run"]]
        assert runs, rel
        for step in runs:
            assert step["env"]["XDIST_WORKERS"] == "${{ steps.budget.outputs.workers }}", rel
            assert '-n "${XDIST_WORKERS:-auto}"' in step["run"], rel
            assert "-n auto" not in step["run"], rel


def test_workers_follow_the_budget_and_never_drop_below_one(tmp_path):
    limits = {"a": str(5608 * 1024 * 1024)}  # 5608 - 1000 reserve = 4608 MB budget
    assert _budget(tmp_path / "1", "/a", limits, worker_mb=2304)["workers"] == "2"
    assert _budget(tmp_path / "2", "/a", limits, worker_mb=1)["workers"] == "4"  # capped at CI_THREADS
    assert _budget(tmp_path / "3", "/a", limits, worker_mb=9999)["workers"] == "1"
    assert "workers" not in _budget(tmp_path / "4", "/a", limits)


def test_a_memory_lease_replaces_the_cgroup_limit(tmp_path):
    """CI_MEM_LEASED_MB (scripts/ci/mem_lease.sh) wins over the runner's own, host-wide cap: lease - reserve."""
    got = _budget(tmp_path, "/a", {"a": 10 * 1024 * _MIB}, reserve=1536, worker_mb=3584, leased_mb=5120)
    assert got == {"ram": "3584", "threads": "4", "workers": "1"}


def test_a_vitest_lease_sizes_four_forks_23520(tmp_path):
    """The frontend lease (7168 MB - 1536 reserve) / 1280 MB per vitest fork = 4 forks, not the 1 of the 3584 pytest figure."""
    got = _budget(tmp_path, "/a", {"a": 10 * 1024 * _MIB}, reserve=1536, worker_mb=1280, leased_mb=7168)
    assert got == {"ram": "5632", "threads": "4", "workers": "4"}
