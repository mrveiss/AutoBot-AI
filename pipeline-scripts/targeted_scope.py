#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Stack-run test selection (#23551): which python tests a stack's changes can reach, or the FULL sentinel.

The selector core is ``targeted_tests.select_tests`` (siblings, guard tests, transitive importers); this file adds what
a *stack* run needs on top and keeps it out of that file for the size ceiling:

* ``full_suite_reason``: the cases where no selection is trustworthy, so the whole suite runs. A changed path
  matches ``FULL_SUITE_GLOBS`` (the root conftest, a testkit, requirements or constraints, pytest
  config, the workflow, action and path-filter files under ``.github/``, the selector itself; any other ``.github/``
  file such as ``dependabot.yml`` is not a trigger, and a nested conftest is not either: ``conftest_tests`` selects
  its subtree); the selector raised; it selected nothing for a non-empty python diff; or the safety net is due
  (every ``TEST_SELECTION_FULL_EVERY``-th stack runs the whole suite so a selector miss is caught by a red full
  run).
* ``path_ref_tests``: a test that names a changed file by path, basename or quoted module stem breaks with it whatever
  it imports (dynamic loads, subprocess calls, tree sweeps). The needles mirror stack-land's pre-check rules.

``repo_tests/`` guards run on every stack regardless; the caller adds them, they are never part of the selection.
"""

from __future__ import annotations

import fnmatch
import os
from typing import Callable, Iterable, List, Mapping, Optional, Sequence, Tuple

from autobot_shared.testfile_names import is_test_filename

#: Printed instead of a test list when the whole suite must run.
FULL_SENTINEL = "FULL"
#: Every N-th stack runs the whole suite (env-backed; the caller passes the stack's ordinal).
ENV_FULL_EVERY, DEFAULT_FULL_EVERY = "TEST_SELECTION_FULL_EVERY", 5
#: Changed-path patterns (``fnmatch``, ``*`` crosses ``/``) after which the whole suite runs. Space-separated extras
#: come from ``TEST_SELECTION_FULL_GLOBS``.
ENV_FULL_GLOBS = "TEST_SELECTION_FULL_GLOBS"
FULL_SUITE_GLOBS = (
    "conftest.py",
    "testkit/*",
    "*/testkit/*",
    "*requirements*.txt",
    "requirements-ci/*",
    "constraints/*",
    "*constraints*.txt",
    "pytest.ini",
    "*pyproject.toml",
    "setup.cfg",
    "tox.ini",
    ".github/workflows/*",
    ".github/actions/*",
    ".github/filters/*",
    "pipeline-scripts/targeted_*",
)
#: ``autobot_shared/`` is not a full-suite trigger (#23551): a change there selects its importers. A selection over this
#: many test files (a hub module) is not a selection and falls back; env-backed, a malformed value raises.
ENV_MAX_CLOSURE, DEFAULT_MAX_CLOSURE = "TEST_SELECTION_MAX_CLOSURE", 1000
SHARED_DIR = "autobot_shared/"
PYTHON_SUFFIXES = (".py", ".pyi")
#: Basenames too common to name one file; searched as ``<parent>/<name>`` instead.
GENERIC_NAMES = frozenset(
    {"__init__.py", "conftest.py", "setup.py", "main.py", "utils.py", "config.py", "index.ts", "index.js", "README.md"}
    | {"package.json", "Makefile", "Dockerfile", "pyproject.toml", "requirements.txt", "tsconfig.json", "CLAUDE.md"}
)
#: A shorter name (``a.py``) names nothing in particular: it is searched as ``<parent>/<name>``.
MIN_NAME_LENGTH = 8


def full_every() -> int:
    """N of the safety net, from the environment; a malformed or non-positive value raises ``ValueError`` naming it."""
    raw = os.environ.get(ENV_FULL_EVERY) or str(DEFAULT_FULL_EVERY)  # an unset repo variable reaches CI as ""
    if not raw.isdigit() or int(raw) < 1:
        raise ValueError(f"{ENV_FULL_EVERY} must be a positive integer, got {raw!r}")
    return int(raw)


def max_closure() -> int:
    """The cap on a shared-code selection, from the environment; empty means the default."""
    raw = os.environ.get(ENV_MAX_CLOSURE) or str(DEFAULT_MAX_CLOSURE)
    if not raw.isdigit() or int(raw) < 1:
        raise ValueError(f"{ENV_MAX_CLOSURE} must be a positive integer, got {raw!r}")
    return int(raw)


def shared_changes(changed: Iterable[str], is_test: Callable[[str], bool]) -> List[str]:
    """The changed non-test python files under ``autobot_shared/``."""
    return [p for p in changed if p.startswith(SHARED_DIR) and p.endswith(".py") and not is_test(p)]


def shared_reason(selected: Sequence[str]) -> str:
    """Why a change to shared code cannot be a selection, or ``""``: the tests reaching it exceed the cap (a hub)."""
    cap = max_closure()
    return f"shared code reaches {len(selected)} test files (cap {cap})" if len(selected) > cap else ""


def is_conftest(path: str) -> bool:
    """A conftest is the one test-file name that is not a test when ``include_conftest`` is off (#21078)."""
    return is_test_filename(path) and not is_test_filename(path, include_conftest=False)


def conftest_reach(reached: Iterable[str], tests: Mapping[str, str], shared_touched: bool) -> Tuple[List[str], str]:
    """``(extra tests, reason)`` for the conftests a change reaches through imports. A conftest shapes every test
    beneath it: the root one reaches the whole suite (full run), as does any conftest reaching shared code; another one
    adds the tests of its own subtree."""
    conftests = sorted(p for p in reached if is_conftest(p))
    if not conftests:
        return [], ""
    if any("/" not in c for c in conftests) or shared_touched:
        return [], f"the change reaches a conftest: {conftests[0]}"
    return conftest_tests(conftests, tests), ""


def full_globs() -> List[str]:
    return [*FULL_SUITE_GLOBS, *os.environ.get(ENV_FULL_GLOBS, "").split()]


def trigger_paths(changed: Iterable[str]) -> List[str]:
    """The changed paths that force the full suite."""
    globs = full_globs()
    return [p for p in changed if any(fnmatch.fnmatch(p, g) for g in globs)]


def conftest_tests(changed: Iterable[str], tests: Mapping[str, str]) -> List[str]:
    """Tests in the subtree of each changed nested conftest: its fixtures reach nothing outside its own directory."""
    dirs = [p.rsplit("/", 1)[0] + "/" for p in changed if "/" in p and is_conftest(p)]
    return sorted(t for t in tests if any(t.startswith(d) for d in dirs))


def safety_net_due(ordinal: Optional[int]) -> bool:
    """True for every N-th stack; ``None`` (no ordinal given: a pre-check, a manual run) never is."""
    return ordinal is not None and ordinal % full_every() == 0


def full_suite_reason(changed: Sequence[str], ordinal: Optional[int] = None) -> str:
    """Why the whole suite must run before any selection is tried, or ``""``."""
    if safety_net_due(ordinal):
        return f"safety-net: stack {ordinal} is a multiple of {full_every()}"
    hits = trigger_paths(changed)
    return f"fallback path: {hits[0]}" if hits else ""


DOC_PREFIXES = ("docs/",)
DOC_SUFFIXES = (".md",)


def unexplained_empty(changed: Sequence[str], selected: Sequence[str], is_frontend: Callable[[str], bool]) -> bool:
    """A diff that selected no test although a path in it is neither documentation nor frontend code: python, a shell
    script, a workflow-adjacent yml, json, SQL, a template. The selector cannot vouch for it, so run everything."""

    def legit(path: str) -> bool:
        return path.startswith(DOC_PREFIXES) or path.endswith(DOC_SUFFIXES) or is_frontend(path)

    return not selected and (not changed or not all(legit(p) for p in changed))  # no paths at all is no evidence


def _name_needles(path: str) -> List[str]:
    base, parent = path.rsplit("/", 1)[-1], path.rpartition("/")[0].rpartition("/")[2]
    if base in GENERIC_NAMES or len(base) < MIN_NAME_LENGTH:
        return [f"{parent}/{base}"] if parent else []
    stem = base[:-3] if base.endswith(".py") else ""
    quoted = [f'"{stem}"', f"'{stem}'"] if "_" in stem else []  # a bare word is also a dict key
    return [base] + ([f"import {stem}", f"from {stem}", f".{stem} import", f".{stem} as "] + quoted if stem else [])


def path_ref_needles(changed: Iterable[str], is_test: Callable[[str], bool]) -> List[str]:
    """Fixed strings a test may use to name a changed non-test file, in order, de-duplicated."""
    out: List[str] = []
    for path in dict.fromkeys(changed):
        if not is_test(path):
            out += _name_needles(path)
    return list(dict.fromkeys(out))


def path_ref_tests(changed: Iterable[str], tests: Mapping[str, str], is_test: Callable[[str], bool]) -> List[str]:
    """Test files whose text contains a needle of a changed file; sorted."""
    needles = path_ref_needles(changed, is_test)
    return sorted(p for p, text in tests.items() if any(n in text for n in needles))
