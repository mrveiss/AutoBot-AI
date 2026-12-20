# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The apt archive and venv caches are saved from the default branch only (#23497).

GitHub Actions caches are branch-scoped: a run reads its own ref's caches and the default branch's. Each stack
branch is new, so an entry a stack run saved is never read again. Every ``actions/cache/save`` step for the
``ci-apt-archives-`` and ``venv-python-suite`` keys must therefore carry the default-branch condition; the
writer is cache-warm.yml, on main. The keys are computed in shell, so a step is also matched by a step
output key (``_KEY_MARKERS``). No network, no code from the workflows is run.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from repo_tests._pr_dispatch import REPO_ROOT, WORKFLOW_GLOBS, action_files

# Any save whose key names a venv or apt cache, or is a step output (the keys are built in shell, so a renamed
# step id still counts), is guarded. The other cache families are not: they have their own homes.
_KEY_MARKERS = re.compile(r"venv|(?<![a-z])apt(?![a-z])|\.outputs\.|\benv\.")
_OTHER_FAMILIES = ("test-durations-", "${{ inputs.cache-key }}")  # test-durations.yml (#22743), smoke-images action
_LOGICAL_NOT = re.compile(r"!(?!=)")
_DEFAULT_BRANCH = re.compile(
    r"github\.ref\s*==\s*format\(\s*'refs/heads/\{0\}'\s*,\s*github\.event\.repository\.default_branch\s*\)"
)


def _is_save(step: dict) -> bool:
    return str(step.get("uses", "")).startswith("actions/cache/save@")


def guarded_key(step: dict) -> bool:
    """True when this save step writes one of the apt archive or venv keys."""
    key = str((step.get("with") or {}).get("key", ""))
    if key.startswith(_OTHER_FAMILIES):
        return False
    return bool(_KEY_MARKERS.search(key))


def _top_level_operands(condition: str) -> list:
    """The ``&&`` operands of ``condition`` at parenthesis depth zero."""
    expr = condition.removeprefix("${{").removesuffix("}}")
    operands, depth, start = [], 0, 0
    for i, char in enumerate(expr):
        depth += (char == "(") - (char == ")")
        if depth == 0 and expr.startswith("&&", i):
            operands.append(expr[start:i])
            start = i + 2
    return [*operands, expr[start:]]


def on_default_branch_only(step: dict) -> bool:
    """True when the gate is a top-level ``&&`` operand, not negated and with no ``||`` to bypass it."""
    condition = " ".join(str(step.get("if", "")).split())
    if "||" in condition:
        return False
    operands = _top_level_operands(condition)
    return any(_DEFAULT_BRANCH.search(op) and not _LOGICAL_NOT.search(op) for op in operands)


def offenders(steps: list) -> list:
    """Names of the guarded save steps that can run on a non-default ref."""
    saves = [s for s in steps if _is_save(s) and guarded_key(s)]
    return [str(s.get("name", s.get("uses"))) for s in saves if not on_default_branch_only(s)]


def _step_lists() -> list:
    """(file, steps) for every workflow job and composite action."""
    found = []
    files = [p for glob in WORKFLOW_GLOBS for p in REPO_ROOT.glob(glob)] + list(action_files())
    for path in sorted(files):
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        found += [(path, job.get("steps") or []) for job in (doc.get("jobs") or {}).values()]
        found += [(path, (doc.get("runs") or {}).get("steps") or [])]
    return found


def _rel(path: Path) -> str:
    return str(path.relative_to(REPO_ROOT))


def test_the_sweep_finds_the_guarded_saves() -> None:
    """An empty population would pass the guard below without checking anything."""
    saves = [s for _, steps in _step_lists() for s in steps if _is_save(s) and guarded_key(s)]
    assert len(saves) >= 4, "apt archive (ci.yml, cache-warm.yml) and both venv saves must be found"


def test_every_guarded_cache_save_is_gated_to_the_default_branch() -> None:
    found = [f"{_rel(path)}: {name}" for path, steps in _step_lists() for name in offenders(steps)]
    assert found == [], "saved from a stack ref, an entry is never read again; gate it to the default branch"


def test_the_matcher_flags_an_ungated_save_and_passes_a_gated_one() -> None:
    gate = "github.ref == format('refs/heads/{0}', github.event.repository.default_branch)"
    apt = {"uses": "actions/cache/save@v6", "with": {"key": "ci-apt-archives-Linux-x"}}
    venv = {"uses": "actions/cache/save@v6", "with": {"key": "${{ steps.env.outputs.venv-key }}"}}
    assert offenders([apt, venv]) == ["actions/cache/save@v6"] * 2
    assert offenders([{**apt, "if": f"success() && {gate}"}, {**venv, "if": f">-\n  {gate}"}]) == []
    assert offenders([{**apt, "if": f"{gate} || always()"}]) != []
    assert offenders([{**apt, "if": "github.ref == 'refs/heads/stack/x'"}]) != []


def test_the_matcher_follows_a_renamed_step_id_and_rejects_a_negated_gate() -> None:
    gate = "github.ref == format('refs/heads/{0}', github.event.repository.default_branch)"
    renamed = {"uses": "actions/cache/save@v6", "with": {"key": "${{ steps.warm-key.outputs.value }}"}}
    assert offenders([renamed]) == ["actions/cache/save@v6"]
    assert offenders([{**renamed, "if": gate}]) == []
    assert offenders([{**renamed, "if": f"!({gate})"}]) != []
    assert offenders([{**renamed, "if": f"success() && !({gate})"}]) != []
    assert offenders([{**renamed, "if": f"!{gate}"}]) != []
    assert offenders([{**renamed, "if": f"success() && !(always() && {gate})"}]) != []
    assert offenders([{**renamed, "if": f"!cancelled() && {gate}"}]) == []


def test_the_matcher_ignores_other_caches_and_restores() -> None:
    other = {"uses": "actions/cache/save@v6", "with": {"key": "test-durations-${{ hashFiles('x') }}"}}
    adapter = {"uses": "actions/cache/save@v6", "with": {"key": "adapter-captcha-x"}}
    smoke = {"uses": "actions/cache/save@v6", "with": {"key": "${{ inputs.cache-key }}"}}
    restore = {"uses": "actions/cache/restore@v6", "with": {"key": "ci-apt-archives-Linux-x"}}
    assert offenders([other, smoke, restore, adapter]) == []
