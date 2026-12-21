# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The python-suite shards reach the self-hosted runner only on a trusted run (#22910).

The repository is public, so code from a fork must never run on the self-hosted host. The
shard job picks ``[self-hosted, autobot-heavy]`` only from a ``pool`` route entry (#23081), and the
route step's trust expression behind it is true only for a push to main, a merge group or a dispatch, only
while the repository variable ``HEAVY_RUNNER`` is ``on`` (the off switch), and never for a
``pull_request`` / ``pull_request_target`` event. Several runners share one host, so the Redis
service must not claim a fixed host port there. EVERY other pooled job follows the one ``runner`` output (#22975, owner
rule 2026-12-09). #23081 (owner 2026-12-12): the shards alone route per shard, and only through the ``route`` step's
``shard_routes`` -- shards beyond HEAVY_RUNNER_CAPACITY overflow to hosted (ci_shard_overflow_23081_test.py).
"""

from __future__ import annotations

import re

import pytest
from repo_tests._ci_shards import ci_document

_HEAVY = ["self-hosted", "autobot-heavy"]


def _jobs() -> dict:
    return ci_document()["jobs"]


def _route() -> dict:
    (step,) = [s for s in _jobs()["changes"]["steps"] if s.get("id") == "route"]
    return step


def _gate() -> str:
    """The trust expression: the `HEAVY` env of the one `route` step, the only place the decision is made."""
    return _route()["env"]["HEAVY"]


_RUNNER = "${{ fromJSON(needs.changes.outputs.runner) }}"


def test_the_route_step_is_the_one_source_of_both_outputs() -> None:
    outputs = _jobs()["changes"]["outputs"]
    assert "heavy_runner" not in outputs, "#23081: routed jobs read their matrix.pool entry, no run-wide boolean"
    assert outputs["runner"] == "${{ steps.route.outputs.runner }}"
    assert "heavy_slots" not in outputs, "no slot count: a trusted run queues every job on the pool"
    run = _route()["run"]
    lines = [line.strip() for line in run.splitlines()]
    # #22945: hosted by default; the pool only on a trusted run while a heavy-labelled runner is online.
    assert "runner='\"ubuntu-latest\"'" in lines
    pooled = (
        'if [ "${HEAVY}" = "true" ] && [ "${POOL_ONLINE}" -gt 0 ]; then runner=\'["self-hosted","autobot-heavy"]\'; fi'
    )
    assert pooled in lines
    assert 'echo "runner=${runner}" >> "$GITHUB_OUTPUT"' in lines


#: #23081: the jobs routed per matrix entry, each from its own list of the one route step.
_ROUTED = {"python-shard": "shard_routes", "provision-packages": "provision_routes"}


@pytest.mark.parametrize("name", sorted(_ROUTED))
def test_routed_job_runs_on_its_entry_from_the_one_route_step(name: str) -> None:
    job = _jobs()[name]
    assert job["runs-on"] == "${{ matrix.runner }}"
    assert job["strategy"]["matrix"]["include"] == f"${{{{ fromJSON(needs.changes.outputs.{_ROUTED[name]}) }}}}"


#: #22912: the jobs that may run on the host, each through the same gate output. short-check holds no secret;
#: provision-packages builds the host venv cache once before the shards start.
_HEAVY_JOBS = {"python-shard", "provision-packages", "short-check"}


def test_no_job_has_a_routing_expression_of_its_own() -> None:
    for name, job in _jobs().items():
        runs_on = str(job.get("runs-on"))
        assert "heavy_slots" not in runs_on and "matrix.shard <=" not in runs_on, f"{name} routes per shard"
        if name not in _HEAVY_JOBS and "self-hosted" in runs_on:
            assert name == "changes", f"{name} names the pool by hand"


@pytest.mark.parametrize("name", sorted(_HEAVY_JOBS - set(_ROUTED)))
def test_every_self_hosted_job_selects_it_through_the_same_output(name: str) -> None:
    """The per-entry routes (#23081) are test_routed_job_runs_on_its_entry_from_the_one_route_step."""
    assert _jobs()[name]["runs-on"] == _RUNNER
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


def _ctx(event: str, ref: str, is_pr: str, same_repo: str, var: str, author: str, is_stack: str, ours: str) -> dict:
    return {
        "github.event_name": event,
        "github.ref": ref,
        "github.repository_owner": "owner",
        "steps.pr.outputs.is-pr": is_pr,
        "steps.pr.outputs.same-repo": same_repo,
        "steps.pr.outputs.author": author,
        "steps.pr.outputs.is-stack": is_stack,
        "inputs.ours": ours,
        "vars.HEAVY_RUNNER": var,
    }


# (event, ref, is_pr, same_repo, var, author, is_stack, ours, expected). `ours` = code WE worked on (#22975).
_ROWS = [
    ("pull_request", "refs/heads/main", "false", "true", "on", "", "false", "", False),
    ("pull_request", "refs/pull/1/merge", "true", "true", "on", "owner", "false", "", False),
    ("pull_request_target", "refs/heads/main", "true", "true", "on", "owner", "false", "", False),
    ("workflow_dispatch", "refs/heads/ci/pr-5", "true", "false", "on", "owner", "false", "", False),
    ("merge_group", "refs/heads/gh-readonly-queue/main/x", "true", "false", "on", "owner", "false", "", False),
    ("merge_group", "refs/heads/gh-readonly-queue/main/x", "false", "false", "on", "", "false", "", False),
    ("push", "refs/heads/feature", "false", "false", "on", "", "false", "", False),
    ("push", "refs/heads/main", "false", "false", "off", "", "false", "", False),
    ("push", "refs/heads/main", "false", "false", "", "", "false", "", False),
    # an external author on a same-repository branch is hosted; so is an unknown (empty) author
    ("workflow_dispatch", "refs/heads/feat", "true", "true", "on", "external", "false", "true", False),
    ("workflow_dispatch", "refs/heads/feat", "true", "true", "on", "", "false", "true", False),
    # a stack is hosted unless the coordinator marked every PR in it ours; unknown/empty is hosted
    ("workflow_dispatch", "refs/heads/stack/x", "false", "false", "on", "", "true", "", False),
    ("workflow_dispatch", "refs/heads/stack/x", "false", "false", "on", "", "true", "false", False),
    ("workflow_dispatch", "refs/heads/stack/x", "false", "false", "on", "", "false", "true", False),
    ("workflow_dispatch", "refs/heads/stack/x", "false", "false", "on", "", "true", "true", True),
    ("workflow_dispatch", "refs/heads/feat", "true", "true", "on", "owner", "false", "", True),
    # a push to main starts no CI (owner rule 2026-12-09); the gate has no push clause, so it is hosted
    ("push", "refs/heads/main", "false", "false", "on", "", "false", "", False),
]


@pytest.mark.parametrize("row", _ROWS)
def test_gate_truth_table(row: tuple) -> None:
    *args, expected = row
    assert evaluate(_gate(), _ctx(*args)) is expected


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
    assert port == "${{ matrix.pool && '6379' || '6379:6379' }}"
    # the port mapping and the runner label both come from the shard's one route entry, so they can never disagree
    assert job["runs-on"] == "${{ matrix.runner }}"


def test_suite_reads_the_mapped_port_from_the_ssot_env_override() -> None:
    steps = _jobs()["python-shard"]["steps"]
    (step,) = [s for s in steps if s.get("name", "").startswith("Point the suite at")]
    assert step["if"] == "runner.environment == 'self-hosted'"
    assert step["env"]["REDIS_HOST_PORT"] == "${{ job.services.redis.ports['6379'] }}"
    assert 'AUTOBOT_REDIS_PORT=${REDIS_HOST_PORT}" >> "$GITHUB_ENV"' in step["run"]
    names = [s.get("name") or s.get("uses") for s in steps]
    assert names.index(step["name"]) < names.index("./.github/actions/setup-python-suite")
