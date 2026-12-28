#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#14550/#14551 — a required check that never triggers is satisfied, not failed.

``code-quality`` only does real work when its ``changes`` job's
``dorny/paths-filter`` reports a ``backend`` path touched — otherwise the
``code-quality`` job itself is skipped, and GitHub branch protection treats a
**skipped** required job the same as a **passing** one. #14550 and #14551
added two guards (``check_requirements_ci_drift.py``,
``check_ci_system_package_provisioning.py``) whose own input files —
``autobot-slm-backend/ansible/roles/backend/tasks/main.yml`` and
``.github/actions/setup-python-suite/action.yml`` — were not covered by that
filter at the time: a PR touching only one of them (say, deleting the
``ffmpeg`` apt line #14550 just added) matched no filter entry, so
``code-quality`` skipped, both ``--audit`` steps never ran, and the guard
could not fire on the exact change it exists to catch.

This is that failure shape one layer up: a guard whose *reach* is narrower
than the thing it claims to cover reads as coverage while providing none. So
each guard now declares its own ``GUARD_INPUT_PATHS`` (the checker's single
source of truth for what it reads), and this module re-derives the filter's
actual reach from ``.github/filters/code-quality-paths.yml`` and asserts every
guarded path is covered by it.

WHERE THE SET LIVES. It used to be an inline ``filters: |`` block inside
``.github/workflows/code-quality.yml``. #15608 extracted it to
``.github/filters/code-quality-paths.yml`` so the complement shim in
``.github/workflows/code-quality-required-context.yml`` could read the SAME set
by reference instead of carrying a second copy that drifts. This checker follows
the set to its new home rather than keeping a third reader of the old location.

WHY THIS IS A SCRIPT AND NOT ONLY A TEST. The failure direction needs a
REQUIRED check for the same reason as its siblings: removing a path filter
entry, or forgetting to add one for a new guard input, makes this scan find
FEWER uncovered paths and go GREENER. ``.github/filters/code-quality-paths.yml``
is itself in scope (it is a filter entry in its own right), so this check runs
on any edit to the filter. ``repo_tests/code_quality_guard_reach_test.py``
imports these functions rather than restating the rule.
"""

from __future__ import annotations

import argparse
import importlib.util
import logging
import pathlib
import re
import sys

# #13842: the sibling-directory insert, so this resolves whether the
# checker is run as a script (`python3 tools/lint/<name>.py`, which CI
# does) or imported as a module. A `tools.lint.` path import works only
# in the second case and fails the first with ModuleNotFoundError.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from _scan_helpers import configure_logging  # noqa: E402
from _scan_helpers import report_audit  # noqa: E402
from _scan_helpers import project_root as repo_root  # noqa: E402

# Plain stdlib logging (matching every other tools/lint/check_*.py in this
# repo): this runs inside `code-quality`, which installs linters only, never
# the application's own dependencies -- so no third-party YAML parser here.
logger = logging.getLogger(__name__)

_WORKFLOW = ".github/workflows/code-quality.yml"
_FILTER_FILE = ".github/filters/code-quality-paths.yml"

#: Checkers whose GUARD_INPUT_PATHS this meta-guard enforces. Add a new entry
#: here whenever a new required-check script gains its own GUARD_INPUT_PATHS.
_GUARDED_CHECKERS = (
    "tools/lint/check_requirements_ci_drift.py",
    "tools/lint/check_ci_system_package_provisioning.py",
    "tools/lint/check_composite_action_step_keys.py",
    "tools/lint/check_requirements_pin_parity.py",
    "tools/lint/check_docs_no_fleet_addressing.py",
    "tools/lint/check_runner_watchdog_schedule.py",
    "tools/lint/check_ci_plane_unenforced_pins.py",
)

#: A bullet may carry a trailing ``# #NNNN`` comment, as YAML (and dorny/paths-filter) allows and the
#: every-addition-cites-an-issue rule (#21205) uses; a bullet only matched bare ended the list there (#21471).
_FILTER_BULLET_RE = re.compile(r"^\s*-\s*'([^']+)'\s*(?:#.*)?$")
_FILTER_COMMENT_RE = re.compile(r"^\s*#")
#: The canonical key, anchored at column zero. A nested ``backend:`` -- a
#: composed filter, or one inside a workflow's ``filters: |`` literal -- is a
#: different set and must not be picked up as this one.
_FILTER_KEY_RE = re.compile(r"^backend:\s*$")


def _load_module(root: pathlib.Path, rel_path: str):
    """Own loader: stdlib-only, because this checker runs in `code-quality`, which installs linters, not autobot_shared.

    Loads a guarded checker by location, registered so dataclasses resolve.

    The ``sys.modules`` assignment before ``exec_module`` is required, not
    incidental: ``@dataclass`` resolves its annotations through
    ``sys.modules[cls.__module__]``, so a module executed without that key
    raises ``AttributeError: 'NoneType' object has no attribute '__dict__'`` on
    import. Without it this loader could not read ANY checker that defines a
    dataclass -- `check_ci_plane_unenforced_pins.py` was the first to try and
    the failure named neither the cause nor the file.

    ``repo_tests/dependency_floor_banner.py`` documents the same trap for the
    same reason; this is that fix, one guard over.
    """
    name = rel_path.replace("/", "_").removesuffix(".py")
    spec = importlib.util.spec_from_file_location(name, root / rel_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        # Never leave a half-executed module registered: the next load would
        # reuse it and report whatever it managed to define before failing.
        sys.modules.pop(name, None)
        raise
    return module


def guarded_input_paths(root: pathlib.Path | None = None) -> dict[str, tuple[str, ...]]:
    """``{checker_path: its GUARD_INPUT_PATHS}`` for every checker in scope."""
    base = root if root is not None else repo_root()
    result: dict[str, tuple[str, ...]] = {}
    for rel_path in _GUARDED_CHECKERS:
        if not (base / rel_path).is_file():
            continue
        module = _load_module(base, rel_path)
        result[rel_path] = tuple(getattr(module, "GUARD_INPUT_PATHS", ()))
    return result


def backend_filter_patterns(root: pathlib.Path | None = None) -> list[str]:
    """The canonical ``backend`` bullet list, parsed without a YAML lib.

    ``configparser``/stdlib ``tomllib`` cannot read a YAML file, and
    ``code-quality`` installs no third-party YAML parser, so this reads the
    bullets literally. The block is located by its column-zero ``backend:``
    key: a nested one -- a composed filter, or a copy inside a workflow's
    ``filters: |`` literal -- is a different set and must not match first.

    Skips blank lines and full-line ``#`` comments WITHOUT ending the block --
    #14650 added a multi-line comment INSIDE the list for the first time, and
    the original version treated any non-bullet line as the end of it, so it
    silently truncated at that comment and read every entry after it,
    including this checker's own guarded paths, as uncovered -- caught by
    rebasing #14550/#14551 onto that change, not by design. dorny/paths-filter
    itself parses the file as real YAML and is unaffected by comments; this
    mirror must not diverge from that by treating one as a terminator.

    Returns ``[]`` when the file or the key is missing, which ``audit_reach``
    turns into a FAILURE rather than a clean scan of nothing (#15608 moved this
    file; a move that silently emptied the set would go greener, not redder).
    """
    base = root if root is not None else repo_root()
    path = base / _FILTER_FILE
    if not path.is_file():
        return []
    patterns: list[str] = []
    in_block = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if not in_block:
            in_block = bool(_FILTER_KEY_RE.match(line))
            continue
        match = _FILTER_BULLET_RE.match(line)
        if match:
            patterns.append(match.group(1))
            continue
        if not line.strip() or _FILTER_COMMENT_RE.match(line):
            continue  # blank line or full-line comment -- keep scanning
        break  # first genuine non-bullet, non-comment line ends the block
    return patterns


def _pattern_regex(pattern: str) -> re.Pattern[str]:
    """Translate a dorny/paths-filter glob (`**`, `*`) to a regex, anchored.

    `**/` becomes an OPTIONAL `(.*/)?`, not a bare `.*/`: gitignore-style
    matching lets `**/foo` match a root-level `foo` with zero path segments,
    and a bare `.*/`  would demand a literal `/` that a top-level file (e.g.
    `requirements-ci.txt` against `**/requirements*.txt`) does not have --
    which would report a covered path as uncovered.
    """
    escaped = re.escape(pattern)
    escaped = escaped.replace(r"\*\*/", "(?:.*/)?")
    escaped = escaped.replace(r"\*\*", ".*")
    escaped = escaped.replace(r"\*", "[^/]*")
    return re.compile(escaped + r"$")


def uncovered_paths(guarded: dict[str, tuple[str, ...]], patterns: list[str]) -> dict[str, list[str]]:
    """Guarded paths matched by NO filter pattern, grouped by owning checker."""
    compiled = [_pattern_regex(p) for p in patterns]
    result: dict[str, list[str]] = {}
    for checker, paths in guarded.items():
        misses = [p for p in paths if not any(rx.search(p) for rx in compiled)]
        if misses:
            result[checker] = misses
    return result


def audit_reach(root: pathlib.Path | None = None) -> tuple[int, list[str]]:
    """Apply the invariant. Returns ``(guarded_paths_checked, problems)``."""
    base = root if root is not None else repo_root()
    problems: list[str] = []

    guarded = guarded_input_paths(base)
    total = sum(len(v) for v in guarded.values())
    if total == 0:
        return 0, ["no GUARD_INPUT_PATHS found on any tracked checker — the guard checked nothing."]

    patterns = backend_filter_patterns(base)
    if not patterns:
        return total, [f"{_FILTER_FILE} parsed to zero `backend` filter patterns — the guard checked nothing."]

    missed = uncovered_paths(guarded, patterns)
    if missed:
        for checker, paths in missed.items():
            problems.append(
                f"{checker} reads {paths}, none of which is covered by the "
                f"`backend` path set in {_FILTER_FILE} — a PR touching only that "
                "path skips the `code-quality` job entirely, and a skipped required "
                "job satisfies branch protection. Add a matching entry to that file "
                f"AND to {_WORKFLOW}'s `on.push.paths` list, which GitHub gives no "
                "include mechanism for (parity is enforced by "
                "pipeline-scripts/check_workflow_path_filters.py)."
            )

    return total, problems


def main(argv: list[str]) -> int:
    configure_logging(logger)
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--audit",
        action="store_true",
        help="verify the code-quality path filter covers every guarded checker's inputs",
    )
    args = parser.parse_args(argv)
    if not args.audit:
        parser.error("nothing to do — pass --audit")
    reached, problems = audit_reach()
    return report_audit(
        logger,
        problems,
        "\ncode-quality guard-reach audit FAILED over %d guarded path(s) (#14550/#14551).",
        "code-quality guard-reach audit clean over %d guarded path(s) (#14550/#14551).",
        reached,
    )


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
