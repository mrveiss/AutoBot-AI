# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Shards beyond HEAVY_RUNNER_CAPACITY overflow to hosted runners (#23081, owner 2026-12-12).

A trusted stack's 8 shards used to serialise on the 4-runner pool behind every other job. The `route` step now
decides per shard and emits `shard_routes`, which python-shard's matrix attaches through `include`. The route
script is EXECUTED here with each input that matters, so the claim is about its verdicts, not its source text.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from repo_tests._ci_shards import ci_document, python_shard_count

_POOL = ["self-hosted", "autobot-heavy"]
_KALI = ["self-hosted", "autobot-kali"]
_HOSTED = "ubuntu-latest"


def _route_step() -> dict:
    return next(step for step in ci_document()["jobs"]["changes"]["steps"] if step.get("id") == "route")


def _outputs(tmp_path: Path, heavy: str, pool_shards: str, kali_shards: str = "") -> dict[str, list[dict]]:
    step = _route_step()
    out = tmp_path / "github_output"
    out.write_text("", encoding="utf-8")
    env = {"PATH": "/usr/bin:/bin", "HEAVY": heavy, "POOL_SHARDS": pool_shards, "KALI_SHARDS": kali_shards}
    env.update({"SHARD_COUNT": step["env"]["SHARD_COUNT"], "GITHUB_OUTPUT": str(out)})
    subprocess.run(["bash", "-c", step["run"]], env=env, check=True)  # nosec B603 B607  # fixed argv, no shell
    lines = out.read_text(encoding="utf-8").splitlines()
    return {k: json.loads(v) for k, v in (ln.split("=", 1) for ln in lines) if k.endswith("_routes")}


def _routes(tmp_path: Path, heavy: str, pool_shards: str, kali_shards: str = "") -> list[dict]:
    return _outputs(tmp_path, heavy, pool_shards, kali_shards)["shard_routes"]


def test_the_route_count_is_the_shard_count() -> None:
    assert int(_route_step()["env"]["SHARD_COUNT"]) == python_shard_count()
    assert _route_step()["env"]["POOL_SHARDS"] == "${{ vars.HEAVY_RUNNER_CAPACITY }}"
    assert _route_step()["env"]["KALI_SHARDS"] == "${{ vars.HEAVY_RUNNER_KALI_SHARDS }}"


@pytest.mark.parametrize(
    ("heavy", "pool_shards", "on_pool"),
    [("true", "2", 2), ("true", "", 8), ("true", "x", 8), ("true", "0", 0), ("false", "2", 0), ("", "8", 0)],
)
def test_only_the_first_capacity_shards_of_a_trusted_run_use_the_pool(
    tmp_path: Path, heavy: str, pool_shards: str, on_pool: int
) -> None:
    routes = _routes(tmp_path, heavy, pool_shards)
    assert [r["shard"] for r in routes] == list(range(1, python_shard_count() + 1))
    for r in routes:
        pooled = r["shard"] <= on_pool
        assert r["pool"] is pooled
        assert r["runner"] == (_POOL if pooled else "ubuntu-latest"), r


def test_the_shard_reads_only_its_route_entry() -> None:
    job = ci_document()["jobs"]["python-shard"]
    assert job["runs-on"] == "${{ matrix.runner }}"
    assert job["strategy"]["matrix"]["include"] == "${{ fromJSON(needs.changes.outputs.shard_routes) }}"
    assert ci_document()["jobs"]["changes"]["outputs"]["shard_routes"] == "${{ steps.route.outputs.shard_routes }}"
    (port,) = job["services"]["redis"]["ports"]
    assert port == "${{ matrix.pool && '6379' || '6379:6379' }}"


@pytest.mark.parametrize(("heavy", "pool_shards"), [("true", "2"), ("true", ""), ("true", "0"), ("false", "2")])
def test_provision_runs_once_per_runner_kind_the_shards_use(tmp_path: Path, heavy: str, pool_shards: str) -> None:
    """A hosted overflow shard needs the hosted provision's .debs (#18102); a pool shard needs the host venv."""
    out = _outputs(tmp_path, heavy, pool_shards)
    kinds = sorted({json.dumps({"runner": r["runner"], "pool": r["pool"]}) for r in out["shard_routes"]})
    assert sorted(json.dumps(r) for r in out["provision_routes"]) == kinds
    job = ci_document()["jobs"]["provision-packages"]
    assert job["strategy"]["matrix"]["include"] == "${{ fromJSON(needs.changes.outputs.provision_routes) }}"
    assert ci_document()["jobs"]["changes"]["outputs"]["provision_routes"] == (
        "${{ steps.route.outputs.provision_routes }}"
    )


#: (heavy, capacity, kali, shards on kali, shards on the shared-host pool); the rest are hosted
_TIERS = [
    ("true", "4", "2", 2, 2),  # the recommended setting: 2 kali, 2 shared host, 4 hosted
    ("true", "4", "", 0, 4),  # unset kali = none
    ("true", "4", "x", 0, 4),  # non-numeric kali = none
    ("true", "4", "0", 0, 4),
    ("true", "4", "9", 4, 0),  # kali above the pool is clamped to the pool: all four pooled shards are kali
    ("true", "", "3", 3, 5),  # unset capacity = every shard pooled, kali takes the first 3
    ("false", "4", "2", 0, 0),  # an untrusted run is all hosted
    ("", "4", "2", 0, 0),
]


def _tier(shard: int, on_kali: int, on_pool: int) -> tuple:
    if shard <= on_kali:
        return _KALI, True
    return (_POOL, True) if shard <= on_kali + on_pool else (_HOSTED, False)


@pytest.mark.parametrize(("heavy", "capacity", "kali", "on_kali", "on_pool"), _TIERS)
def test_a_trusted_run_fills_kali_then_the_shared_pool_then_hosted(
    tmp_path: Path, heavy: str, capacity: str, kali: str, on_kali: int, on_pool: int
) -> None:
    out = _outputs(tmp_path, heavy, capacity, kali)
    routes = out["shard_routes"]
    assert [r["shard"] for r in routes] == list(range(1, python_shard_count() + 1))
    for r in routes:
        assert (r["runner"], r["pool"]) == _tier(r["shard"], on_kali, on_pool), r
    kinds = {json.dumps({"runner": r["runner"], "pool": r["pool"]}, sort_keys=True) for r in routes}
    provision = [json.dumps(r, sort_keys=True) for r in out["provision_routes"]]
    assert sorted(provision) == sorted(kinds) and len(provision) == len(set(provision)), out["provision_routes"]


def test_the_kali_provision_job_has_its_own_name() -> None:
    name = ci_document()["jobs"]["provision-packages"]["name"]
    assert "autobot-kali" in name and "' (kali)'" in name and "' (pool)'" in name
