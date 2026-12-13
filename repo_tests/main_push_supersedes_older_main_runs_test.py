# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A newer push to main cancels the superseded main runs of workflows needing no per-commit result (#22981).

A stack landing pushes 4-5 main commits back to back. CI no longer runs on a push to main (owner rule 2026-12-09), so
only the post-merge automation below still listens to it. The workflows below cancel the run of an older main commit;
ci.yml and ratchet-base-guard.yml have no push trigger, are never cancelled by a main push, and key per run.

#23060: ci.yml and coverage.yml have NO push trigger and ci.yml's group has no per-commit arm; both are pinned at the
bottom of this file.
"""

import re

import pytest
from repo_tests._paths import repo_root

yaml = pytest.importorskip("yaml", reason="PyYAML needed to parse the workflows")

WORKFLOW_DIR = repo_root() / ".github" / "workflows"

#: The workflows that still run on a push to main (post-merge automation, not CI: see no_ci_on_push_to_main_test.py)
#: and need no per-commit result.
SUPERSEDED_ON_MAIN_PUSH = [
    "self-hosted-runner-health",
]

# Per-commit on purpose (#19283), or they publish something consumed later / queue by design.
NEVER_CANCEL_ON_MAIN_PUSH = ["ci", "ratchet-base-guard", "train-content-gate"]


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


@pytest.mark.parametrize("event", ["schedule", "workflow_dispatch"])
@pytest.mark.parametrize("name", SUPERSEDED_ON_MAIN_PUSH)
def test_a_schedule_or_dispatch_run_is_never_cancelled_by_a_main_push(name, event):
    push_group = _group(name, _context("push"))
    first, second = _group(name, _context(event, run_id="1")), _group(name, _context(event, run_id="2"))
    assert first != push_group, f"{name}.yml: a {event} run shares the main-push group"
    assert first != second, f"{name}.yml: {event} runs must each get their own group"


@pytest.mark.parametrize("name", NEVER_CANCEL_ON_MAIN_PUSH)
def test_per_commit_workflows_do_not_cancel_on_a_main_push(name):
    cancel = _concurrency(name)["cancel-in-progress"]
    assert cancel in (False, "${{ inputs.pr_number != '' }}"), f"{name}.yml must key per commit on main (#19283)"
    assert not _push_run_cancels(name)


def _on_triggers(workflow: dict) -> dict:
    """The ``on:`` block of a parsed workflow (YAML 1.1 reads a bare ``on`` key as ``True``)."""
    return workflow.get("on", workflow.get(True)) or {}


def _group_names_the_commit(workflow: dict) -> bool:
    return "github.sha" in str((workflow.get("concurrency") or {}).get("group", ""))


_WITH_PUSH_AND_DISPATCH = "on:\n  push:\n    branches: [main]\n  workflow_dispatch:\njobs: {}\n"
_WITHOUT_PUSH_OR_DISPATCH = "on:\n  merge_group:\njobs: {}\n"
_SHA_GROUP = "concurrency:\n  group: wf-${{ github.sha }}\njobs: {}\n"
_REF_GROUP = "concurrency:\n  group: wf-${{ github.ref }}\njobs: {}\n"


def test_the_trigger_and_group_checks_trip_on_a_contrast_pair():
    """Each guard below must fail its planted bad workflow and pass its planted good one."""
    bad, good = yaml.safe_load(_WITH_PUSH_AND_DISPATCH), yaml.safe_load(_WITHOUT_PUSH_OR_DISPATCH)
    assert "push" in _on_triggers(bad) and "push" not in _on_triggers(good)
    assert "workflow_dispatch" in _on_triggers(bad) and "workflow_dispatch" not in _on_triggers(good)
    assert _group_names_the_commit(yaml.safe_load(_SHA_GROUP))
    assert not _group_names_the_commit(yaml.safe_load(_REF_GROUP))


@pytest.mark.parametrize("name", ["ci", "coverage"])
def test_ci_and_coverage_have_no_push_trigger_on_main(name):
    """#23060: a push to main starts no ci.yml or coverage.yml run; the stack run proving the tree is the evidence."""
    triggers = _on_triggers(yaml.safe_load((WORKFLOW_DIR / f"{name}.yml").read_text(encoding="utf-8")))
    assert "push" not in triggers, f"{name}.yml declares a push trigger"
    assert "workflow_dispatch" in triggers, f"{name}.yml lost its dispatch trigger"


def test_ci_concurrency_has_no_per_commit_push_arm():
    assert not _group_names_the_commit({"concurrency": _concurrency("ci")})


def test_each_main_push_gets_its_own_train_content_group_keyed_on_its_commit():
    """#22910: `train-landed` checks that THIS train reached main; a later train's push must not cancel it."""
    first = {**_context("push"), "github.sha": "a" * 40}
    second = {**_context("push"), "github.sha": "b" * 40}
    assert _group("train-content-gate", first) != _group("train-content-gate", second)
    assert _group("train-content-gate", first) == _group("train-content-gate", {**first, "github.run_id": "2"})
    assert not _push_run_cancels("train-content-gate")
    pr = {**_context("workflow_dispatch", pr_number="7"), "github.sha": "c" * 40}
    assert _eval(_concurrency("train-content-gate")["cancel-in-progress"], pr) is True
