# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A newer push to main cancels the superseded main runs of workflows needing no per-commit result (#22981).

A stack landing pushes 4-5 main commits back to back; each queued a full set of main workflows and starved the
runners. The workflows below cancel the run of an older main commit; ratchet-base-guard.yml keys per commit on
purpose (#19283) and must NOT.

#23060: ci.yml and coverage.yml have NO push trigger (main is proven by the stack run whose tree equals it), so the
former `ci` per-commit pin is replaced by the invariant pinned at the bottom of this file.
"""

import re

import pytest
from repo_tests._paths import repo_root

yaml = pytest.importorskip("yaml", reason="PyYAML needed to parse the workflows")

WORKFLOW_DIR = repo_root() / ".github" / "workflows"

SUPERSEDED_ON_MAIN_PUSH = [
    "actionlint",
    "ansible-file-references",
    "ansible-role-facts-test",
    "company-os-contract",
    "company-os-workflow-e2e",
    "constraint-drift",
    "docs-liquid-tags",
    "duplication-guard",
    "frontend-codegen-drift",
    "frontend-typecheck-regression",
    "hardened-smoke-test",
    "llm-optimization-real-torch",
    "mcp-dxt-pack",
    "phase_validation",
    "slm-migration-gate",
    "slm-postgres-copy",
    "ssot-coverage",
    "trajectory-eval",
    "train-content-gate",
    "self-hosted-runner-health",
    "pr-merge-conflict-gate",
]

# Per-commit on purpose (#19283), or they publish something consumed later / queue by design.
NEVER_CANCEL_ON_MAIN_PUSH = ["ratchet-base-guard"]


def _concurrency(name: str) -> dict:
    return yaml.safe_load((WORKFLOW_DIR / f"{name}.yml").read_text(encoding="utf-8"))["concurrency"]


_TOKEN = re.compile(r"\s*(\|\||&&|==|!=|\(|\)|,|'(?:[^']|'')*'|[A-Za-z_][\w.]*)")


def _tokens(expr: str) -> list:
    out, pos = [], 0
    while pos < len(expr.rstrip()):
        m = _TOKEN.match(expr, pos)
        assert m, f"unsupported expression syntax at {expr[pos:]!r}"
        out.append(m.group(1))
        pos = m.end()
    return out


class _Eval:
    """Evaluate the few operators the concurrency expressions use: || && == != ( ) format() 'str' github.* inputs.*."""

    def __init__(self, expr: str, ctx: dict):
        self.t, self.i, self.ctx = _tokens(expr), 0, ctx

    def _peek(self):
        return self.t[self.i] if self.i < len(self.t) else None

    def _next(self):
        tok = self.t[self.i]
        self.i += 1
        return tok

    def parse(self):
        value = self._or()
        assert self._peek() is None, f"trailing tokens {self.t[self.i:]}"
        return value

    def _or(self):
        left = self._and()
        while self._peek() == "||":
            self._next()
            right = self._and()
            left = left if _truthy(left) else right
        return left

    def _and(self):
        left = self._cmp()
        while self._peek() == "&&":
            self._next()
            right = self._cmp()
            left = right if _truthy(left) else left
        return left

    def _cmp(self):
        left = self._atom()
        while self._peek() in ("==", "!="):
            op = self._next()
            right = self._atom()
            left = (left == right) if op == "==" else (left != right)
        return left

    def _atom(self):
        tok = self._next()
        if tok == "(":
            value = self._or()
            assert self._next() == ")"
            return value
        if tok.startswith("'"):
            return tok[1:-1].replace("''", "'")
        if tok == "format":
            assert self._next() == "("
            args = [self._or()]
            while self._peek() == ",":
                self._next()
                args.append(self._or())
            assert self._next() == ")"
            return args[0].format(*args[1:])
        assert tok in self.ctx, f"unknown context value {tok}"
        return self.ctx[tok]


def _truthy(value) -> bool:
    return value not in ("", None, False, 0)


_TEMPLATE = re.compile(r"\$\{\{((?:(?!\}\}).)*)\}\}")


def _eval(value, ctx: dict):
    """Evaluate a YAML scalar: a bool, or text with `${{ ... }}` segments (a lone segment keeps its own type)."""
    if isinstance(value, bool):
        return value
    whole = _TEMPLATE.fullmatch(value.strip())
    if whole:
        return _Eval(whole.group(1), ctx).parse()
    return _TEMPLATE.sub(lambda m: str(_Eval(m.group(1), ctx).parse()), value)


def _context(event: str, pr_number: str = "", run_id: str = "1") -> dict:
    return {
        "github.workflow": "wf",
        "github.event_name": event,
        "github.ref": "refs/heads/main",
        "github.run_id": run_id,
        "inputs.pr_number": pr_number,
    }


def _group(name: str, ctx: dict) -> str:
    return str(_eval(_concurrency(name)["group"], ctx)).replace("wf", name, 1)


def _push_run_cancels(name: str) -> bool:
    """Whether a push to main cancels the in-progress run of its group."""
    return bool(_eval(_concurrency(name)["cancel-in-progress"], _context("push")))


@pytest.mark.parametrize("name", SUPERSEDED_ON_MAIN_PUSH)
def test_a_main_push_cancels_the_superseded_main_run(name):
    assert _push_run_cancels(name), f"{name}.yml does not cancel a superseded main-push run"


def test_two_main_pushes_share_a_group_so_the_newer_cancels_the_older():
    for name in SUPERSEDED_ON_MAIN_PUSH:
        assert _group(name, _context("push", run_id="1")) == _group(name, _context("push", run_id="2")), name


# pr-merge-conflict-gate groups per event: its scheduled sweep never cancels (a cancelled sweep leaves later PRs
# unchecked) and a push can only cancel another push, so its schedule/dispatch groups are not run-unique.
PER_EVENT_GROUP = {"pr-merge-conflict-gate"}


@pytest.mark.parametrize("event", ["schedule", "workflow_dispatch"])
@pytest.mark.parametrize("name", SUPERSEDED_ON_MAIN_PUSH)
def test_a_schedule_or_dispatch_run_is_never_cancelled_by_a_main_push(name, event):
    push_group = _group(name, _context("push"))
    first, second = _group(name, _context(event, run_id="1")), _group(name, _context(event, run_id="2"))
    assert first != push_group, f"{name}.yml: a {event} run shares the main-push group"
    if name in PER_EVENT_GROUP:
        assert event == "workflow_dispatch" or not _eval(_concurrency(name)["cancel-in-progress"], _context(event))
    else:
        assert first != second, f"{name}.yml: {event} runs must each get their own group"


# No `pr_number` dispatch input: it only ever runs for main, so there is no per-PR group to preserve.
NO_PR_NUMBER_INPUT = PER_EVENT_GROUP | {"self-hosted-runner-health"}


@pytest.mark.parametrize("name", [n for n in SUPERSEDED_ON_MAIN_PUSH if n not in NO_PR_NUMBER_INPUT])
def test_a_dispatch_with_a_pr_number_keeps_the_per_pr_group_and_cancels(name):
    ctx = _context("workflow_dispatch", pr_number="42")
    assert _group(name, ctx).endswith("pr-42")
    assert _eval(_concurrency(name)["cancel-in-progress"], ctx) is True


def test_train_content_gate_groups_main_pushes_by_ref_not_sha():
    group = _concurrency("train-content-gate")["group"]
    assert "github.ref" in group and "github.sha" not in group


@pytest.mark.parametrize("name", NEVER_CANCEL_ON_MAIN_PUSH)
def test_per_commit_workflows_do_not_cancel_on_a_main_push(name):
    cancel = _concurrency(name)["cancel-in-progress"]
    assert cancel in (False, "${{ inputs.pr_number != '' }}"), f"{name}.yml must key per commit on main (#19283)"
    assert not _push_run_cancels(name)


@pytest.mark.parametrize("name", ["ci", "coverage"])
def test_ci_and_coverage_have_no_push_trigger_on_main(name):
    """#23060: a push to main starts no ci.yml or coverage.yml run; the stack run proving the tree is the evidence."""
    triggers = yaml.safe_load((WORKFLOW_DIR / f"{name}.yml").read_text(encoding="utf-8"))
    triggers = triggers.get("on", triggers.get(True))  # YAML 1.1 reads a bare `on` key as True
    assert "push" not in triggers, f"{name}.yml declares a push trigger"
    assert "workflow_dispatch" in triggers, f"{name}.yml lost its dispatch trigger"


def test_ci_concurrency_has_no_per_commit_push_arm():
    assert "github.sha" not in _concurrency("ci")["group"]
