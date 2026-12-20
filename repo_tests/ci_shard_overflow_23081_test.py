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


def _outputs(
    tmp_path: Path,
    heavy: str,
    pool_shards: str,
    kali_shards: str = "",
    kali_online: str = "8",
    pool_online: str = "16",  # heavy-labelled runners include the kali ones: shared = pool_online - kali_online
    light_online: str = "8",
) -> dict[str, list[dict]]:
    step = _route_step()
    out = tmp_path / "github_output"
    out.write_text("", encoding="utf-8")
    env = {"PATH": "/usr/bin:/bin", "HEAVY": heavy, "POOL_SHARDS": pool_shards, "KALI_SHARDS": kali_shards}
    env.update(
        {"KALI_ONLINE": kali_online, "POOL_ONLINE": pool_online, "LIGHT_ONLINE": light_online}
    )  # #22945: the `live` step's counts
    env.update({"SHARD_COUNT": step["env"]["SHARD_COUNT"], "GITHUB_OUTPUT": str(out)})
    subprocess.run(["bash", "-c", step["run"]], env=env, check=True)  # nosec B603 B607  # fixed argv, no shell
    lines = out.read_text(encoding="utf-8").splitlines()
    return {
        k: json.loads(v) for k, v in (ln.split("=", 1) for ln in lines) if k.endswith("_routes") or k.endswith("runner")
    }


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


def _tiers(tmp_path: Path, kali_online: str, pool_online: str, capacity: str = "4", kali: str = "2") -> list[tuple]:
    routes = _outputs(tmp_path, "true", capacity, kali, kali_online, pool_online)["shard_routes"]
    return [(r["runner"], r["pool"]) for r in routes]


def _expect(on_kali: int, on_pool: int) -> list[tuple]:
    return [_tier(shard, on_kali, on_pool) for shard in range(1, python_shard_count() + 1)]


#: #22945, (kali online, heavy-labelled online, shards on kali, shards on the shared pool); the rest are hosted
_LIVENESS = [
    ("2", "4", 2, 2),  # all online: unchanged from the static route
    ("0", "4", 0, 4),  # kali offline: its shards fall through to the shared pool (4 = capacity)
    ("0", "2", 0, 2),  # kali offline, two pool runners: the pooled tier is capped at 2, the rest hosted
    ("0", "0", 0, 0),  # kali and pool offline: everything hosted
    ("2", "2", 2, 0),  # the kali runners carry the heavy label too: 2 heavy - 2 kali = 0 shared-host runners
    ("2", "3", 2, 1),  # 3 heavy - 2 kali = 1 shared-host runner caps the pooled tier at 1
    ("1", "4", 1, 3),  # one kali runner online caps the kali tier at 1; its other shard goes pooled
    ("2", "1", 2, 0),  # fewer heavy-labelled runners than kali ones never goes negative
    ("", "", 0, 0),  # a failed query (empty counts) is hosted, never queued
]


@pytest.mark.parametrize(("kali_online", "pool_online", "on_kali", "on_pool"), _LIVENESS)
def test_a_tier_without_an_online_runner_gets_no_shards(
    tmp_path: Path, kali_online: str, pool_online: str, on_kali: int, on_pool: int
) -> None:
    assert _tiers(tmp_path, kali_online, pool_online) == _expect(on_kali, on_pool)


def _live_outputs(tmp_path: Path, gh_body: str, heavy_on: str = "true", token: str = "x") -> tuple[dict[str, str], str]:
    step = next(s for s in ci_document()["jobs"]["live"]["steps"] if s.get("id") == "live")
    (tmp_path / "bin").mkdir()
    gh = tmp_path / "bin" / "gh"
    gh.write_text("#!/bin/bash\n" + gh_body, encoding="utf-8")
    gh.chmod(0o755)
    out = tmp_path / "github_output"
    out.write_text("", encoding="utf-8")
    (tmp_path / "summary.md").write_text("", encoding="utf-8")
    env = {"PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin", "GH_TOKEN": token, "REPO": "o/r", "HEAVY_ON": heavy_on}
    env.update({"GITHUB_OUTPUT": str(out), "RUNNER_TEMP": str(tmp_path)})
    env["GITHUB_STEP_SUMMARY"] = str(tmp_path / "summary.md")  # #23452: the visible failure entry
    # The step sources the real scripts/lib/retry.sh from the workspace (retry_gh, #22828); no backoff wait.
    env.update({"GITHUB_WORKSPACE": str(Path(__file__).resolve().parents[1]), "GH_RETRY_BACKOFF_SECONDS": "0"})
    # fixed argv, no shell; -e as GitHub runs a step (bash -e {0}), so the fail-safe branches are proven under it
    done = subprocess.run(  # nosec B603 B607
        ["bash", "-e", "-c", step["run"]], env=env, check=True, capture_output=True, text=True
    )
    pairs = (ln.split("=", 1) for ln in out.read_text(encoding="utf-8").splitlines())
    return dict(pairs), done.stdout


def test_live_counts_online_runners_per_label(tmp_path: Path) -> None:
    listing = "printf 'autobot-heavy\\nautobot-kali\\nautobot-heavy\\nautobot-light\\n'"
    counts, _ = _live_outputs(tmp_path, listing)
    assert counts == {"kali_online": "1", "pool_online": "2", "light_online": "1"}


def _summary(tmp_path: Path) -> str:
    return (tmp_path / "summary.md").read_text(encoding="utf-8")


def test_live_a_failed_query_counts_zero_and_reports_an_error(tmp_path: Path) -> None:
    """#23452: an ::error:: line and a step summary entry, not a warning the annotations API drops."""
    counts, stdout = _live_outputs(tmp_path, "echo 'HTTP 403' >&2; exit 1")
    assert counts == {"kali_online": "0", "pool_online": "0", "light_online": "0"}
    assert "::error::runner query failed" in stdout and "HTTP 403" in stdout and "::warning::" not in stdout
    assert "fully hosted (#23452)" in _summary(tmp_path) and "HTTP 403" in _summary(tmp_path)


def test_live_names_the_missing_secret_and_does_not_query(tmp_path: Path) -> None:
    """#23452: an unset AUTOBOT_RUNNER_READ_TOKEN is reported by name, and the API is never called without it."""
    called = tmp_path / "gh_called"
    counts, stdout = _live_outputs(tmp_path, f"touch {called}; exit 1", token="")
    assert counts == {"kali_online": "0", "pool_online": "0", "light_online": "0"}
    assert not called.exists()
    assert "::error::" in stdout and "AUTOBOT_RUNNER_READ_TOKEN secret is not set" in stdout
    assert "AUTOBOT_RUNNER_READ_TOKEN secret is not set" in _summary(tmp_path)


def test_live_a_good_query_reports_nothing(tmp_path: Path) -> None:
    _, stdout = _live_outputs(tmp_path, "printf 'autobot-heavy\\n'")
    assert "::error::" not in stdout and _summary(tmp_path) == ""


def test_live_does_not_query_when_heavy_runner_is_off(tmp_path: Path) -> None:
    counts, stdout = _live_outputs(tmp_path, "exit 1", heavy_on="false", token="")
    assert counts == {"kali_online": "0", "pool_online": "0", "light_online": "0"}
    assert "::error::" not in stdout and _summary(tmp_path) == ""  # HEAVY off: hosted by design, not a failure


def test_live_reads_only_the_dedicated_runner_read_token() -> None:
    """#23452: Administration: read only, from its own secret; never the push PAT, never a GITHUB_TOKEN fallback."""
    step = next(s for s in ci_document()["jobs"]["live"]["steps"] if s.get("id") == "live")
    assert step["env"]["GH_TOKEN"] == "${{ secrets.AUTOBOT_RUNNER_READ_TOKEN }}"
    env = _route_step()["env"]
    assert env["KALI_ONLINE"] == "${{ needs.live.outputs.kali_online }}"
    assert env["POOL_ONLINE"] == "${{ needs.live.outputs.pool_online }}"


def test_live_is_a_hosted_job_and_changes_waits_for_it() -> None:
    """#22945: the query cannot run on the runner it decides about, so `changes` needs a hosted `live`."""
    jobs = ci_document()["jobs"]
    assert jobs["live"]["runs-on"] == _HOSTED and "needs" not in jobs["live"]
    assert jobs["changes"]["needs"] == ["live"]
    assert jobs["live"]["outputs"]["pool_online"] == "${{ steps.live.outputs.pool_online }}"


def test_live_error_is_one_line_and_never_starts_a_workflow_command(tmp_path: Path) -> None:
    _, stdout = _live_outputs(tmp_path, "printf '::error::boom\\nsecond line\\r' >&2; exit 1")
    (error,) = [ln for ln in stdout.splitlines() if "runner query failed" in ln]
    assert error.startswith("::error::") and "(#22945): ::" not in error and "failed: ::" not in error
    assert "boom second line" in error
    assert len([ln for ln in stdout.splitlines() if ln.startswith("::")]) == 1


def test_live_is_skipped_for_a_mirrored_fork_head() -> None:
    step = next(s for s in ci_document()["jobs"]["live"]["steps"] if s.get("id") == "live")
    assert step["if"] == "${{ !startsWith(github.ref, 'refs/heads/ci/pr-') }}"


@pytest.mark.parametrize(
    ("heavy", "kali", "pool", "light", "runner", "gate"),
    [
        ("true", "2", "4", "2", ["self-hosted", "autobot-heavy"], ["self-hosted", "autobot-light"]),  # all online
        ("true", "0", "0", "2", _HOSTED, ["self-hosted", "autobot-light"]),  # no heavy runner: `runner` hosted
        ("true", "2", "2", "0", ["self-hosted", "autobot-heavy"], _HOSTED),  # no light runner: gates hosted
        ("true", "0", "0", "0", _HOSTED, _HOSTED),
        ("true", "", "", "", _HOSTED, _HOSTED),  # a failed query
        ("false", "2", "4", "2", _HOSTED, _HOSTED),  # untrusted run
    ],
)
def test_the_run_wide_runners_follow_the_online_runners(
    tmp_path: Path, heavy: str, kali: str, pool: str, light: str, runner: object, gate: object
) -> None:
    """#22945: `runner` and `gate_runner` are the pool only while a runner of their label is online, independently."""
    out = _outputs(tmp_path, heavy, "4", "2", kali, pool, light)
    assert (out["runner"], out["gate_runner"]) == (runner, gate)


def test_changes_survives_a_failed_live_job_and_runs_hosted() -> None:
    """#22945: `changes` still runs when `live` fails (its outputs are empty, which every reader treats as hosted)."""
    changes = ci_document()["jobs"]["changes"]
    assert changes["if"] == "${{ !cancelled() }}"
    assert "pool_online != ''" in " ".join(str(changes["runs-on"]).split())
