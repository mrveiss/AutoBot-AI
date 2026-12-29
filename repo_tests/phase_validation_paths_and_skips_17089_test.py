# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Phase validation must not report what it did not check (#17089).

Two defects, one report. "Phase 6: Enhanced UI/UX" read **100% complete** while
the UI was visibly inconsistent, because:

1. ``--ci-mode`` skips the endpoint, service and feature checks -- correctly, CI
   has no live stack -- but skipping removed them from the DENOMINATOR as well,
   and the phase figure is ``passed / total``. Phase 6's two surviving checks
   were "``App.vue`` exists" and "``package.json`` exists". 2/2 = 100%.
2. 14 of the 15 paths in the feature-check lambdas pointed at the
   pre-reorganization layout (``src/``, ``backend/``, ``autobot-vue/``), so even
   with a live stack those checks could only ever fail. #7496's comment says the
   paths were refreshed; it refreshed the criteria dict and not the lambdas.

WHY THE PATH GUARD READS THE SOURCE WITH ``ast`` INSTEAD OF IMPORTING IT.
``phase_validation_system`` imports ``aiohttp``, ``psutil``, ``requests`` and
``autobot_shared.redis_client`` at module scope. Importing it here would make a
path guard depend on a live-ish environment, and importing
``autobot_shared.redis_client`` has side effects -- it generates and writes
secret key material when none is configured. A guard must not mutate the tree it
guards. So the paths are read as data, the way ``tools/lint/prepush_selection``
reads its record.

The first defect, the score itself, is held in ``phase_score_policy_test.py``.
"""

from __future__ import annotations

import ast
from pathlib import Path

from repo_tests._paths import repo_root

from tools.lint import _parse_cache as parse_cache

_SYSTEM = Path("autobot-infrastructure/shared/scripts/phase_validation_system.py")

#: The `files`/`directories` entries across all ten phases. A floor, not an
#: equality: phases may gain criteria. Below it, the parse found less than the
#: tree holds and the assertions built on it would be weaker than they look.
_MIN_CRITERIA_PATHS = 30

#: Path literals inside the feature-check lambdas. 15 today; the floor exists so
#: a lambda shape this parser stops recognising fails loudly instead of
#: silently checking nothing -- the vacuity failure that let 14 dead paths sit
#: unnoticed.
_MIN_LAMBDA_PATHS = 12


def _tree(source: str | None = None) -> ast.Module:
    """The system module's AST, or a fixture's.

    Parameterised so the path scanners can be exercised on synthetic source. A
    scanner that can only be pointed at the real tree can only ever report
    "nothing missing", which is indistinguishable from "saw nothing" -- the
    failure this whole issue is about, applied to its own guard.
    """
    if source is not None:
        return parse_cache.parse(source)
    return parse_cache.parse((repo_root() / _SYSTEM).read_text(encoding="utf-8"))


def _criteria_paths() -> list[tuple[str, str]]:
    """``(phase, path)`` for every `files`/`directories` entry in PHASE_CRITERIA."""
    block = next(
        stmt
        for node in ast.walk(_tree())
        if isinstance(node, ast.ClassDef)
        for stmt in node.body
        if isinstance(stmt, ast.Assign) and any(getattr(t, "id", "") == "PHASE_CRITERIA" for t in stmt.targets)
    )
    found: list[tuple[str, str]] = []
    for phase_key, criteria in zip(block.value.keys, block.value.values):
        phase = ast.literal_eval(phase_key)
        for key, value in zip(criteria.keys, criteria.values):
            if ast.literal_eval(key) not in ("files", "directories"):
                continue
            for element in value.elts:
                found.append((phase, ast.literal_eval(element)))
    return found


def _module_string_constants(tree: ast.Module) -> dict[str, str]:
    """Module-level ``NAME = "text"`` assignments, for resolving path pieces.

    The feature checks compose paths as ``root / _SHARED_SCRIPTS / "x.py"``, so a
    scanner that only collects string literals sees ``"x.py"`` and misses the
    directory. Resolving the constant is what keeps this guard looking at the
    same path the code builds.
    """
    constants: dict[str, str] = {}
    for stmt in tree.body:
        if not isinstance(stmt, ast.Assign) or len(stmt.targets) != 1:
            continue
        target = stmt.targets[0]
        if isinstance(target, ast.Name) and isinstance(stmt.value, ast.Constant):
            if isinstance(stmt.value.value, str):
                constants[target.id] = stmt.value.value
    return constants


def _joined_path(node: ast.AST, constants: dict[str, str]) -> str | None:
    """Flatten a ``root / a / b`` division chain into ``"a/b"``.

    ``None`` when any operand is neither a string constant nor a known
    module-level string -- an unresolvable piece must not silently yield a
    shorter path that then "exists".
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return "" if node.id == "root" else constants.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        left = _joined_path(node.left, constants)
        right = _joined_path(node.right, constants)
        if left is None or right is None:
            return None
        return f"{left}/{right}".lstrip("/")
    return None


def _lambda_paths(source: str | None = None) -> list[tuple[int, str]]:
    """``(line, path)`` for every repo-relative path a feature-check lambda builds."""
    tree = _tree(source)
    constants = _module_string_constants(tree)
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Lambda):
            continue
        for inner in ast.walk(node):
            if not (isinstance(inner, ast.BinOp) and isinstance(inner.op, ast.Div)):
                continue
            joined_path = _joined_path(inner, constants)
            # No `"/" in joined_path` requirement: that silently dropped every
            # single-segment path, and `src`/`tests` are exactly the roots this
            # guard exists to catch. Only `root / ...` chains reach here, so a
            # non-path string cannot be collected by accident.
            if joined_path and not joined_path.startswith(("/api", "http", "//")):
                found.append((inner.lineno, joined_path))
    # A nested chain yields its prefix as well as the whole; keep only the
    # longest path per line, which is the one the code actually opens.
    longest: dict[int, str] = {}
    for line, path in found:
        if len(path) > len(longest.get(line, "")):
            longest[line] = path
    return sorted(longest.items())


def _criteria_gate_lists() -> list[tuple[str, list[str]]]:
    """``(phase, authoritative_gates)`` for phases that declare them."""
    block = next(
        stmt
        for node in ast.walk(_tree())
        if isinstance(node, ast.ClassDef)
        for stmt in node.body
        if isinstance(stmt, ast.Assign) and any(getattr(t, "id", "") == "PHASE_CRITERIA" for t in stmt.targets)
    )
    out: list[tuple[str, list[str]]] = []
    for phase_key, criteria in zip(block.value.keys, block.value.values):
        for key, value in zip(criteria.keys, criteria.values):
            if ast.literal_eval(key) == "authoritative_gates":
                out.append((ast.literal_eval(phase_key), [ast.literal_eval(e) for e in value.elts]))
    return out


class TestEveryReferencedPathExists:
    """AC2: a criterion pointing at a path that is gone measures nothing."""

    def test_the_parse_found_the_criteria_paths(self) -> None:
        paths = _criteria_paths()
        assert len(paths) >= _MIN_CRITERIA_PATHS, (
            f"only {len(paths)} criteria paths parsed (floor {_MIN_CRITERIA_PATHS}); "
            "PHASE_CRITERIA's shape changed and the existence check below is now weaker "
            "than it appears"
        )

    def test_every_criteria_path_exists(self) -> None:
        root = repo_root()
        missing = [f"{phase}: {path}" for phase, path in _criteria_paths() if not (root / path).exists()]
        assert not missing, "phase criteria reference paths that do not exist:\n  " + "\n  ".join(missing)

    def test_the_parse_found_the_lambda_paths(self) -> None:
        paths = _lambda_paths()
        assert len(paths) >= _MIN_LAMBDA_PATHS, (
            f"only {len(paths)} lambda paths parsed (floor {_MIN_LAMBDA_PATHS}); the feature "
            "checks changed shape and this guard has stopped seeing them, which is how 14 "
            "dead paths went unnoticed"
        )

    def test_every_feature_check_path_exists(self) -> None:
        root = repo_root()
        missing = [
            f"{_SYSTEM}:{line} -> {path}" for line, path in _lambda_paths() if not (root / path.split("*")[0]).exists()
        ]
        assert (
            not missing
        ), "feature checks point at paths that do not exist, so they can only ever " "report False:\n  " + "\n  ".join(
            missing
        )


class TestEveryMethodItCallsOnItselfExists:
    """Every ``self._x()`` resolves to a ``def _x`` in the class.

    Added because writing this PR broke it: removing a superseded method with a
    slice bounded by the next ``    def `` swallowed the ``    async def`` that
    followed it, deleting ``_validate_phase_features`` while its call site
    stayed. ``python -m py_compile`` passed -- Python resolves attribute names at
    call time, so a missing method is invisible until the line runs, and in
    ``--ci-mode`` that line is inside the branch CI does not take.

    A guard belongs here rather than in the commit that caused it: the file is
    974 lines of methods calling each other, run by a workflow whose failure
    mode is a zero-maturity fallback that looks like a legitimate result.
    """

    def test_no_self_call_points_at_a_missing_method(self) -> None:
        source = (repo_root() / _SYSTEM).read_text(encoding="utf-8")
        tree = parse_cache.parse(source)

        defined = {node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
        called = {
            node.func.attr
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "self"
        }

        assert called, "parsed no self-calls at all -- this guard would be vacuous"
        missing = sorted(called - defined)
        assert not missing, (
            f"{_SYSTEM} calls methods on itself that are not defined: {missing}. "
            "py_compile cannot see this; only running the line can."
        )


class TestTheProgressionManagerDoesNotPromoteOnPresence:
    """The consumer where this defect had teeth (#17089).

    ``phase_progression_manager`` calls ``validate_all_phases()`` and then
    decided a phase was completed from a bare percentage -- so a ``--ci-mode``
    run, in which only file-existence checks execute, could mark a phase
    complete and PROGRESS it on "the files are present". The percentage it read
    no longer exists when anything was skipped, and this pins that it asks the
    honest field instead of reintroducing a numeric read.
    """

    _CONSUMER = Path("autobot-backend/phase_progression_manager.py")

    def test_it_gates_on_complete_and_not_on_a_bare_percentage(self) -> None:
        source = (repo_root() / self._CONSUMER).read_text(encoding="utf-8")

        assert (
            "from scripts.phase_validation_system import PhaseValidator" in source
        ), "this guard's premise is that this module consumes the validator; the import is gone"
        assert '["completion_percentage"]' not in source, (
            "phase_progression_manager reads `completion_percentage` from validation results "
            "again. That key is absent whenever a check group was skipped, so this both "
            "KeyErrors and -- if defaulted -- promotes phases on file presence (#17089)."
        )
        assert source.count('["complete"]') >= 2, (
            "both progression decisions must consult `complete`, which is False whenever " "anything was skipped"
        )


class TestTheScannerSeesSingleSegmentPaths:
    """The contrast pair this guard shipped without (#17089 review).

    The filter required ``"/" in joined``, which silently dropped every
    single-segment path -- so ``root / "src"``, ``root / "tests"`` and
    ``root / "scripts"`` were never collected, and `src`/`tests` are exactly the
    pre-reorganisation roots this PR exists to remove. The guard reported
    "15 of 15 paths exist" while not looking at four more, two of them missing.

    This is the same defect the scanner itself hit earlier in this PR, one layer
    out: there, extracting a constant made it see 4 paths instead of 15 and the
    FLOOR caught it, because a floor asserts a population. Here there was no
    floor over single-segment paths, so the blind spot was silent. A fixture
    carrying a missing single-segment path is what a floor cannot supply.
    """

    def test_a_missing_single_segment_path_is_collected(self) -> None:
        source = 'checks = {"x": lambda: (root / "definitely_absent_dir").exists()}\n'

        collected = [path for _, path in _lambda_paths(source)]

        assert "definitely_absent_dir" in collected, (
            "a single-segment path was not collected, so a dead check against a bare "
            f"directory would go unreported; got {collected}"
        )

    def test_a_url_is_still_excluded(self) -> None:
        # The other half: widening to single segments must not start treating
        # endpoint strings as filesystem paths.
        source = (
            "checks = {\n"
            '  "a": lambda: self._check("/api/system/health"),\n'
            '  "b": lambda: self._check("https://example.invalid/x"),\n'
            "}\n"
        )

        collected = [path for _, path in _lambda_paths(source)]

        assert collected == [], f"URLs and endpoints are not filesystem paths; got {collected}"

    def test_every_single_segment_root_in_the_live_tree_exists(self) -> None:
        root = repo_root()
        missing = [
            f"{_SYSTEM}:{line} -> {path}"
            for line, path in _lambda_paths()
            if "/" not in path and not (root / path.split("*")[0]).exists()
        ]

        assert not missing, "feature checks point at bare directories that do not exist:\n  " + "\n  ".join(missing)


def _glob_checks(source: str | None = None) -> list[tuple[int, str, str, bool]]:
    """``(line, base, pattern, recursive)`` for every ``.glob``/``.rglob`` check."""
    tree = _tree(source)
    constants = _module_string_constants(tree)
    found: list[tuple[int, str, str, bool]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and func.attr in ("glob", "rglob")):
            continue
        base = _joined_path(func.value, constants)
        if base is None or not node.args:
            continue
        first = node.args[0]
        if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
            continue
        found.append((node.lineno, base, first.value, func.attr == "rglob"))
    return found


class TestNoFeatureCheckIsDeadOnArrival:
    """A check whose glob matches nothing reports False forever (#17089).

    The trap this closes is one this PR fell into. Correcting
    ``autobot-vue/src/components`` to ``autobot-frontend/src/components`` made
    the DIRECTORY right and left the CHECK dead, because ``glob`` does not
    recurse and those components live in subdirectories. The path guard passed --
    it only asked whether the base directory existed -- so "15 of 15 paths
    exist" was true and "every check can pass" was false. Four checks were dead
    at that point: two Terminal/Settings globs and two against a repo-root
    ``scripts/`` that holds no security or profiling scripts.

    Existence of a path is not evidence that a check can succeed. This asserts
    the stronger property.
    """

    def test_the_parse_found_the_glob_checks(self) -> None:
        checks = _glob_checks()

        assert len(checks) >= 6, (
            f"only {len(checks)} glob checks parsed; the feature-check shape changed and this "
            "guard has stopped seeing them"
        )

    def test_every_glob_check_matches_at_least_one_file(self) -> None:
        root = repo_root()
        dead = []
        for line, base, pattern, recursive in _glob_checks():
            directory = root / base
            if not directory.is_dir():
                dead.append(f"{_SYSTEM}:{line} -> {base} is not a directory")
                continue
            matches = directory.rglob(pattern) if recursive else directory.glob(pattern)
            if not any(matches):
                dead.append(
                    f"{_SYSTEM}:{line} -> ({base}).{'rglob' if recursive else 'glob'}" f"({pattern!r}) matches nothing"
                )

        assert not dead, (
            "these feature checks can only ever report False -- the path exists but the "
            "pattern matches no file, so the check is dead on arrival:\n  " + "\n  ".join(dead)
        )

    def test_a_glob_matching_nothing_is_reported(self) -> None:
        # The positive control, on a fixture: without it this guard is satisfied
        # by a parser that returns an empty list for every input.
        source = 'checks = {"x": lambda: any((root / "repo_tests").glob("*definitely_no_such_file*"))}\n'

        checks = _glob_checks(source)

        assert len(checks) == 1, checks
        line, base, pattern, recursive = checks[0]
        assert base == "repo_tests" and pattern == "*definitely_no_such_file*" and recursive is False
        assert not any((repo_root() / base).glob(pattern)), "the fixture's premise is that it matches nothing"

    def test_recursion_is_recorded_because_it_changes_the_answer(self) -> None:
        # `glob` vs `rglob` is the difference between dead and alive for the
        # Terminal/Settings checks, so the guard must not flatten them.
        plain = _glob_checks('checks = {"a": lambda: any((root / "x").glob("*y*"))}\n')
        deep = _glob_checks('checks = {"a": lambda: any((root / "x").rglob("*y*"))}\n')

        assert plain[0][3] is False
        assert deep[0][3] is True
