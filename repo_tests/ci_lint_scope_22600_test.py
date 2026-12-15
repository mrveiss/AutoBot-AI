# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""CI's black, isort, flake8 and autoflake lint exactly the files the pre-commit hooks lint (#22600).

The choice, stated once: the scope is ``.pre-commit-config.yaml``. CI does not carry a second list; each lint step
in ``_gate-code-quality.yml`` takes its files from ``tools/lint/hook_scope.py <hook>``, which applies the hook's own
``files`` / ``exclude`` and the top-level ``exclude`` the way pre-commit does. The failure this prevents: CI ran the
four tools over ``autobot-backend/ autobot-slm-backend/ autobot_shared/`` while the hooks run repo-wide, so two files
main's own hooks reject reached main under a green gate.

Read structurally off the workflow, so it holds without running a tool: every invocation of one of the four tools
must be introduced by ``hook_scope.py <the same tool> --`` and must name no hard-coded package directory. The
contrast fixtures prove a hard-coded step and a step wired to another tool's scope are both refused, and the floor
requires all four tools to be found: a scan that matched nothing would otherwise read as a clean workflow.
What this does not prove is that the tools pass over the whole scope: that is the first CI run.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from typing import Any

import pytest
import yaml
from repo_tests._paths import repo_root

from tools.lint._comment_syntax import code_lines

_ROOT = repo_root()
_WORKFLOW = _ROOT / ".github" / "workflows" / "_gate-code-quality.yml"
_TOOLS = ("black", "isort", "flake8", "autoflake")
_INVOKES = re.compile(r"-m\s+(" + "|".join(_TOOLS) + r")\b")
_HARDCODED_DIR = re.compile(r"\bautobot[-_][a-z-]*/|\bautobot_shared/")


def _load_helper():
    spec = importlib.util.spec_from_file_location("hook_scope", _ROOT / "tools" / "lint" / "hook_scope.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


hook_scope = _load_helper()


def _code(step: dict[str, Any]) -> str:
    """The step's script without comment lines, so prose naming a command or a directory is not one."""
    return "\n".join(line.text for line in code_lines(str(step.get("run", "")), name="step.sh"))


def lint_scope_problems(steps: list[dict[str, Any]]) -> tuple[list[str], set[str]]:
    """``(problems, tools_seen)`` over *steps*: EACH tool invocation must be routed through its own hook's scope.

    Judged per invocation, not per step: a step with one routed call and one bare ``python3 -m black dir/`` is
    refused for the bare one.
    """
    problems: list[str] = []
    seen: set[str] = set()
    for step in steps:
        for line in _code(step).splitlines():
            for match in _INVOKES.finditer(line):
                tool = match.group(1)
                seen.add(tool)
                head = line[: match.start()]
                if not re.search(rf"hook_scope\.py\s+{tool}\s+--\s+python3\s*$", head):
                    problems.append(f"{step.get('name')!r}: {tool} is not run via hook_scope.py {tool} --")
                if _HARDCODED_DIR.search(line):
                    problems.append(f"{step.get('name')!r}: hard-coded package directory in a {tool} invocation")
    return problems, seen


def _workflow_jobs() -> dict[str, list[dict[str, Any]]]:
    jobs = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    return {name: job.get("steps", []) for name, job in jobs.items()}


def test_every_lint_step_takes_its_files_from_the_hook_scope() -> None:
    lint_jobs = 0
    for name, steps in _workflow_jobs().items():
        problems, seen = lint_scope_problems(steps)
        assert not problems, "\n".join(problems)
        if seen:
            lint_jobs += 1
            assert seen == set(_TOOLS), f"job {name!r} lints with {sorted(seen)} only; each lint job runs all four"
    assert lint_jobs, "no job runs black/isort/flake8/autoflake; the scan stopped matching, or the lint job was dropped"


def test_no_tracked_stub_file_exists_while_the_suffixes_are_shared() -> None:
    """``hook_scope.PYTHON_SUFFIXES`` gives every hook ``.pyi``; flake8 and autoflake select ``types: [python]``.

    Equal today only because no ``.pyi`` is tracked. When one lands, key the suffixes per hook (#22600 review).
    """
    helpers = hook_scope._scan_helpers
    try:
        stubs = [path for _, path in helpers.tracked_modes(_ROOT, "*.pyi")]
    except helpers.EmptyEnumeration:  # the helper refuses to return []: no tracked stub is this empty listing
        stubs = []
    assert stubs == [], f"tracked .pyi files {stubs}: give flake8/autoflake a .py-only suffix set in hook_scope.py"


def test_a_tool_killed_by_a_signal_is_not_a_pass(tmp_path) -> None:
    """``returncode`` is negative for a signal; the worst-code fold must not read it as clean."""
    kill = [sys.executable, "-c", "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"]
    assert hook_scope.run_over(kill, ["x"], tmp_path) != 0


def test_one_bare_invocation_beside_a_routed_one_is_flagged() -> None:
    step = {"name": "v", "run": _ROUTED["run"] + "\npython3 -m black --check scripts/"}
    problems, _ = lint_scope_problems([step])
    assert len(problems) == 1 and "not run via" in problems[0]


@pytest.mark.parametrize("key", _TOOLS)
def test_each_tool_has_exactly_one_hook_to_take_its_scope_from(key: str) -> None:
    config = hook_scope.load_config(_ROOT)
    assert hook_scope.find_hook(config, key)["id"] == key


_HARDCODED = {"name": "x", "run": "python3 -m black --check --line-length=120 autobot-backend/ autobot_shared/"}
_OTHER_TOOLS_SCOPE = {"name": "y", "run": "python3 tools/lint/hook_scope.py black -- python3 -m isort --check-only"}
_ROUTED = {"name": "z", "run": "python3 tools/lint/hook_scope.py black -- python3 -m black --check --line-length=120"}
_PROSE_ONLY = {
    "name": "w",
    "run": "# python3 -m black autobot-backend/\npython3 tools/lint/hook_scope.py black -- python3 -m black",
}


def test_a_hardcoded_directory_step_is_flagged() -> None:
    problems, _ = lint_scope_problems([_HARDCODED])
    assert len(problems) == 2


def test_a_step_wired_to_another_tools_scope_is_flagged() -> None:
    problems, seen = lint_scope_problems([_OTHER_TOOLS_SCOPE])
    assert seen == {"isort"} and problems


def test_routed_steps_pass_and_comments_are_not_code() -> None:
    assert lint_scope_problems([_ROUTED, _PROSE_ONLY]) == ([], {"black"})


def _selected(key: str, path: str) -> bool:
    config = hook_scope.load_config(_ROOT)
    return hook_scope.selects(path, config, hook_scope.find_hook(config, key))


@pytest.mark.parametrize(
    ("key", "path", "expected"),
    [
        ("black", "repo_tests/a_test.py", True),
        ("black", "tools/lint/x.pyi", True),
        ("black", "autobot-infrastructure/x.py", False),
        ("black", "autobot-backend/readme.md", False),
        ("black", "node_modules/x/y.py", False),
        ("flake8", "tests/unit/a.py", False),
        ("flake8", "autobot-backend/code_analysis/a.py", False),
        ("flake8", "autobot-backend/api/a.py", True),
        ("flake8-undefined-names", "autobot-infrastructure/x.py", True),
    ],
)
def test_the_scope_applies_the_hooks_own_filters(key: str, path: str, expected: bool) -> None:
    assert _selected(key, path) is expected
