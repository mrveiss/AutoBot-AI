# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The python-suite shards reach the self-hosted runner only on a trusted run (#22910).

The repository is public, so code from a fork must never run on the self-hosted host. The
shard job picks ``[self-hosted, autobot-heavy]`` only when ``changes.outputs.heavy_runner`` is
``'true'``, and that output is true only for a push to main, a merge group or a dispatch, only
while the repository variable ``HEAVY_RUNNER`` is ``on`` (the off switch), and never for a
``pull_request`` / ``pull_request_target`` event. Several runners share one host, so the Redis
service must not claim a fixed host port there.
"""

from __future__ import annotations

from repo_tests._ci_shards import ci_document

_HEAVY = ["self-hosted", "autobot-heavy"]


def _jobs() -> dict:
    return ci_document()["jobs"]


def _gate() -> str:
    return _jobs()["changes"]["outputs"]["heavy_runner"]


def test_shard_runs_on_heavy_runner_only_through_the_gate_output() -> None:
    runs_on = _jobs()["python-shard"]["runs-on"]
    assert "needs.changes.outputs.heavy_runner == 'true'" in runs_on
    assert 'fromJSON(\'["self-hosted","autobot-heavy"]\')' in runs_on
    assert runs_on.rstrip("} ").endswith("|| 'ubuntu-latest'")


def test_only_the_python_shard_job_selects_self_hosted() -> None:
    for name, job in _jobs().items():
        if name != "python-shard":
            assert "self-hosted" not in str(job.get("runs-on")), f"{name} must not select self-hosted"


def test_gate_requires_the_off_switch_variable() -> None:
    assert "vars.HEAVY_RUNNER == 'on'" in _gate()


def test_gate_never_admits_a_pull_request_event() -> None:
    gate = _gate()
    assert "pull_request" not in gate
    assert "pull_request_target" not in gate
    for event in ("merge_group", "workflow_dispatch"):
        assert f"github.event_name == '{event}'" in gate
    assert "github.event_name == 'push' && github.ref == 'refs/heads/main'" in gate
    assert "same-repo == 'true'" in gate


def test_workflow_has_no_fork_code_trigger() -> None:
    triggers = ci_document().get("on") or ci_document().get(True)
    assert "pull_request" not in triggers and "pull_request_target" not in triggers


def test_redis_service_port_is_ephemeral_on_self_hosted_and_6379_on_hosted() -> None:
    job = _jobs()["python-shard"]
    (port,) = job["services"]["redis"]["ports"]
    assert "needs.changes.outputs.heavy_runner == 'true' && '6379' || '6379:6379'" in port


def test_suite_reads_the_mapped_port_from_the_ssot_env_override() -> None:
    steps = _jobs()["python-shard"]["steps"]
    (step,) = [s for s in steps if "Redis port" in s.get("name", "")]
    assert step["if"] == "runner.environment == 'self-hosted'"
    assert step["env"]["REDIS_HOST_PORT"] == "${{ job.services.redis.ports['6379'] }}"
    assert 'AUTOBOT_REDIS_PORT=${REDIS_HOST_PORT}" >> "$GITHUB_ENV"' in step["run"]
    names = [s.get("name") or s.get("uses") for s in steps]
    assert names.index(step["name"]) < names.index("./.github/actions/setup-python-suite")
