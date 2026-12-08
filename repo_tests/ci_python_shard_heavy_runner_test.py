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
service must not claim a fixed host port there. ``provision-packages`` and ``short-check`` follow the
shards through the same output (#22912).
"""

from __future__ import annotations

import re

import pytest
from repo_tests._ci_shards import ci_document

_HEAVY = ["self-hosted", "autobot-heavy"]


def _jobs() -> dict:
    return ci_document()["jobs"]


def _gate() -> str:
    return _jobs()["changes"]["outputs"]["heavy_runner"]


def test_shard_runs_on_heavy_runner_only_through_the_gate_output() -> None:
    runs_on = _jobs()["python-shard"]["runs-on"]
    assert "needs.changes.outputs.heavy_runner == 'true'" in runs_on
    assert "matrix.shard <= fromJSON(needs.changes.outputs.heavy_shards)" in runs_on
    assert 'fromJSON(\'["self-hosted","autobot-heavy"]\')' in runs_on
    assert runs_on.rstrip("} ").endswith("|| 'ubuntu-latest'")


#: #22912: the jobs that may run on the host, each through the same gate output. short-check holds no secret;
#: provision-packages builds the host venv cache once before the shards start.
_HEAVY_JOBS = {"python-shard", "provision-packages", "short-check"}


def test_only_the_gated_jobs_select_self_hosted() -> None:
    for name, job in _jobs().items():
        if name not in _HEAVY_JOBS:
            assert "self-hosted" not in str(job.get("runs-on")), f"{name} must not select self-hosted"


@pytest.mark.parametrize("name", sorted(_HEAVY_JOBS))
def test_every_self_hosted_job_selects_it_through_the_same_gate(name: str) -> None:
    runs_on = _jobs()[name]["runs-on"]
    if name == "python-shard":
        assert "needs.changes.outputs.heavy_runner == 'true'" in runs_on
    else:
        # these follow the pool whenever it takes any shard: heavy_runner and a non-zero share
        assert "heavy_runner == 'true' && needs.changes.outputs.heavy_shards != '0'" in runs_on
    assert "changes" in _jobs()[name]["needs"]


def test_gate_requires_the_off_switch_variable() -> None:
    assert "vars.HEAVY_RUNNER == 'on'" in _gate()


_TOKEN = re.compile(r"\s*(==|!=|&&|\|\||\(|\)|'[^']*'|[A-Za-z_][\w.\-]*)")


def _tokens(expr: str) -> list[str]:
    out, pos = [], 0
    while pos < len(expr.rstrip()):
        m = _TOKEN.match(expr, pos)
        assert m, f"cannot tokenise {expr[pos:]!r}"
        out.append(m.group(1))
        pos = m.end()
    return out


def evaluate(expr: str, ctx: dict[str, str]) -> bool:
    """Evaluate the `${{ ... }}` expression: ==, !=, &&, ||, parentheses, strings and context refs."""
    body = expr.strip()
    assert body.startswith("${{") and body.endswith("}}")
    toks = _tokens(body[3:-2])
    pos = 0

    def atom() -> str | bool:
        nonlocal pos
        tok = toks[pos]
        pos += 1
        if tok == "(":
            val = or_()
            assert toks[pos] == ")"
            pos += 1
            return val
        if tok.startswith("'"):
            return tok[1:-1]
        assert tok in ctx, f"unknown context ref {tok}"
        return ctx[tok]

    def cmp_() -> str | bool:
        nonlocal pos
        left = atom()
        while pos < len(toks) and toks[pos] in ("==", "!="):
            op = toks[pos]
            pos += 1
            right = atom()
            left = (left == right) if op == "==" else (left != right)
        return left

    def and_() -> str | bool:
        nonlocal pos
        left = cmp_()
        while pos < len(toks) and toks[pos] == "&&":
            pos += 1
            right = cmp_()
            left = left and right
        return left

    def or_() -> str | bool:
        nonlocal pos
        left = and_()
        while pos < len(toks) and toks[pos] == "||":
            pos += 1
            right = and_()
            left = left or right
        return left

    result = or_()
    assert pos == len(toks), f"trailing tokens {toks[pos:]}"
    return bool(result)


def _gate_for(event: str, ref: str, is_pr: str, same_repo: str, var: str) -> bool:
    ctx = {
        "github.event_name": event,
        "github.ref": ref,
        "steps.pr.outputs.is-pr": is_pr,
        "steps.pr.outputs.same-repo": same_repo,
        "vars.HEAVY_RUNNER": var,
    }
    return evaluate(_gate(), ctx)


@pytest.mark.parametrize(
    ("event", "ref", "is_pr", "same_repo", "var", "expected"),
    [
        ("pull_request", "refs/heads/main", "false", "true", "on", False),
        ("pull_request", "refs/pull/1/merge", "true", "true", "on", False),
        ("pull_request_target", "refs/heads/main", "true", "true", "on", False),
        ("workflow_dispatch", "refs/heads/ci/pr-5", "true", "false", "on", False),
        ("merge_group", "refs/heads/gh-readonly-queue/main/x", "true", "false", "on", False),
        ("push", "refs/heads/feature", "false", "false", "on", False),
        ("push", "refs/heads/main", "false", "false", "off", False),
        ("push", "refs/heads/main", "false", "false", "", False),
        ("workflow_dispatch", "refs/heads/ci/pr-5", "true", "true", "on", True),
        ("workflow_dispatch", "refs/heads/stack/x", "false", "false", "on", True),
        ("merge_group", "refs/heads/gh-readonly-queue/main/x", "false", "false", "on", True),
        ("push", "refs/heads/main", "false", "false", "on", True),
    ],
)
def test_gate_truth_table(event: str, ref: str, is_pr: str, same_repo: str, var: str, expected: bool) -> None:
    assert _gate_for(event, ref, is_pr, same_repo, var) is expected


def test_pr_context_step_has_no_if_so_it_fails_the_job_instead_of_skipping() -> None:
    """The gate admits an empty `is-pr` only because this step always runs and fails closed."""
    steps = _jobs()["changes"]["steps"]
    (step,) = [s for s in steps if s.get("id") == "pr"]
    assert step["uses"] == "./.github/actions/pr-context"
    assert "if" not in step and "continue-on-error" not in step


def test_redis_port_startup_check_follows_the_suite_setup() -> None:
    steps = _jobs()["python-shard"]["steps"]
    names = [s.get("name") or s.get("uses") for s in steps]
    (check,) = [s for s in steps if "resolves the exported Redis port" in s.get("name", "")]
    assert check["if"] == "runner.environment == 'self-hosted'"
    assert "resolve_redis_endpoint" in check["run"]
    assert names.index(check["name"]) > names.index("./.github/actions/setup-python-suite")


def test_workflow_has_no_fork_code_trigger() -> None:
    triggers = ci_document().get("on") or ci_document().get(True)
    assert "pull_request" not in triggers and "pull_request_target" not in triggers


def test_redis_service_port_is_ephemeral_on_self_hosted_and_6379_on_hosted() -> None:
    job = _jobs()["python-shard"]
    (port,) = job["services"]["redis"]["ports"]
    gate = (
        "needs.changes.outputs.heavy_runner == 'true' "
        "&& matrix.shard <= fromJSON(needs.changes.outputs.heavy_shards)"
    )
    assert f"{gate} && '6379' || '6379:6379'" in port
    # the port mapping and the runner label key on the same per-shard condition, so they can never disagree
    assert gate in _jobs()["python-shard"]["runs-on"]


def test_suite_reads_the_mapped_port_from_the_ssot_env_override() -> None:
    steps = _jobs()["python-shard"]["steps"]
    (step,) = [s for s in steps if "Redis port" in s.get("name", "")]
    assert step["if"] == "runner.environment == 'self-hosted'"
    assert step["env"]["REDIS_HOST_PORT"] == "${{ job.services.redis.ports['6379'] }}"
    assert 'AUTOBOT_REDIS_PORT=${REDIS_HOST_PORT}" >> "$GITHUB_ENV"' in step["run"]
    names = [s.get("name") or s.get("uses") for s in steps]
    assert names.index(step["name"]) < names.index("./.github/actions/setup-python-suite")


def _share(var: str) -> int:
    """Mirror the `heavy` step in `changes`: a plain integer of up to three digits, else 2."""
    step = next(s for s in _jobs()["changes"]["steps"] if s.get("id") == "heavy")
    assert "[0-9]{1,3}" in step["run"] and "shards=2" in step["run"]
    return int(var, 10) if re.fullmatch(r"[0-9]{1,3}", var) else 2


def _lands_on_pool(heavy: str, shard: int, var: str, key: str) -> bool:
    job = _jobs()["python-shard"]
    expr = job["runs-on"] if key == "runs-on" else job["services"]["redis"]["ports"][0]
    cut = " && fromJSON('[" if key == "runs-on" else " && '6379'"
    cond = expr.strip()[3:-2].split(cut)[0]
    cond = cond.replace("fromJSON(needs.changes.outputs.heavy_shards)", str(_share(var)))
    cond = cond.replace("needs.changes.outputs.heavy_runner", repr(heavy)).replace("matrix.shard", str(shard))
    return bool(eval(cond.replace("&&", "and"), {"__builtins__": {}}))  # noqa: S307 - repo-owned expression


@pytest.mark.parametrize("key", ["runs-on", "ports"])
@pytest.mark.parametrize("heavy", ["true", "false"])
@pytest.mark.parametrize("shard", [1, 2, 3, 8])
@pytest.mark.parametrize(("var", "share"), [("", 2), ("0", 0), ("2", 2), ("9", 9), ("abc", 2), ("-1", 2), ("1e9", 2)])
def test_pool_share_truth_table(heavy: str, shard: int, var: str, share: int, key: str) -> None:
    expected = heavy == "true" and shard <= share
    assert _lands_on_pool(heavy, shard, var, key) is expected
