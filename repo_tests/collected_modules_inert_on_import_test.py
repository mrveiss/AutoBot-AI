# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A module pytest may import must not exit the interpreter (#14917).

``autobot-infrastructure/shared/scripts/test_alertmanager.py`` printed a status
summary at module scope and finished with a bare ``sys.exit(0)``. It matches
``python_files = test_*.py``, so pointing pytest at the directory that holds it
did not produce a failing test — ``SystemExit`` was raised *inside the
collector*, pytest died with ``INTERNALERROR``, and every other module in that
session went with it. One file blacks out a whole shard, and the report that
comes back is not "1 failure", it is nothing at all.

That is why this is a first-class bug and not a quirk: the blast radius is the
session, and the damage is silence.

Scanning found a **second** module with the identical defect,
``test_grafana_integration.py``, which #14917 did not name. That is the reason
this guard exists rather than a one-line fix: the population was never derived,
so nobody knew how big it was.

What is checked, and what is deliberately allowed:

* **banned** — a call to ``sys.exit`` / ``exit`` / ``quit`` / ``os._exit``, or a
  ``raise SystemExit``, reachable at import time.
* **allowed** — the same call inside a function, or inside an
  ``if __name__ == "__main__":`` block. 46 modules do exactly that and are
  correct: pytest never executes either. A guard that failed them would be
  ignored within a week, and an ignored guard is an absent one.

The file patterns come from ``pytest.ini`` rather than from a literal, so a
project that adds a third ``python_files`` pattern is covered on the day it
does, and the population floor fails loudly if the sweep ever stops matching.
"""

from __future__ import annotations

import ast
import configparser
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._reach import declare
from repo_tests._tracked import tracked_paths_under

from autobot_shared.ast_own_scope import enclosing_parts
from autobot_shared.isolated_git import git, make_repo
from tools.lint import _parse_cache as parse_cache
from tools.lint._main_guard import is_main_guard

_REPO_ROOT = repo_root()
_PYTEST_INI = _REPO_ROOT / "pytest.ini"

# Directories pytest itself never descends into, plus the worktree pool: other
# sessions' checkouts are not this branch's subject and must never be read.
_SKIP = {
    ".git",
    ".worktrees",
    # Harness territory: tooling config plus the agent worktrees checked out
    # under it, which hold other branches' work in progress and are not always
    # parseable. pytest's own testpaths never reach it either, so nothing here
    # is collectable and nothing here is this sweep's subject. #14985 — the two
    # sibling guards already skip it, and so does
    # first_party_imports_resolve_test.py.
    ".claude",
    "__pycache__",
    "node_modules",
    ".venv",
    "venv",
    "dist",
    "build",
    ".tox",
}

# Measured on this branch: 1978 modules match, 0 are fatal, 49 are correctly
# guarded. (#14985 re-measured: 1973/2/46 when this guard was written, then
# #14980 fixed both fatal modules and `.claude` moved into _SKIP above, taking
# five never-collected modules out of the walk.) A floor, not an equality — but
# far enough below the real number that a sweep which has silently stopped
# matching cannot pass by finding nothing.
_MIN_GUARDED_EXITS = 30

_EXIT_NAMES = {"exit", "_exit", "quit"}


def _python_file_patterns(root: Path = _REPO_ROOT) -> list[str]:
    """pytest's own ``python_files`` globs, read from the config it will use.

    Returns ``[]`` when *root* has no ``pytest.ini`` at all -- the empty-tree
    case `reach_declarations_test` drives this through (#15928) -- rather than
    asserting, so `_collectable_modules` below reads it as an empty population
    instead of a raise. A ``pytest.ini`` that EXISTS but declares no
    ``python_files`` is still a real misconfiguration and still asserts.
    """
    ini = root / "pytest.ini"
    if not ini.is_file():
        return []
    parser = configparser.ConfigParser(inline_comment_prefixes=("#",))
    parser.read(ini, encoding="utf-8")
    patterns = parser.get("pytest", "python_files", fallback="").split()
    assert patterns, "pytest.ini declares no python_files — cannot derive the population"
    return patterns


def _matches(path: Path, patterns: list[str]) -> bool:
    return any(path.match(pattern) for pattern in patterns)


def _parse_module(path: Path) -> ast.Module:
    """Parse one swept file, failing loudly and by name if it cannot be parsed.

    This sweep is a denylist walk from the repo root, filtered only by ``_SKIP``,
    so it reaches files pytest's ``testpaths`` allowlist never would: scratch
    copies, templates, half-written drafts. An unparseable one must never read as
    "clean" -- skipping it silently is the exact under-reporting failure this
    guard exists to catch -- so it is raised as a failure that names the file and
    says how to take it out of the sweep on purpose.
    """
    try:
        return parse_cache.parse(path.read_text(encoding="utf-8"))
    except SyntaxError as exc:
        relative = path.relative_to(_REPO_ROOT)
        raise AssertionError(
            f"{relative}:{exc.lineno or 0} is not parseable Python ({exc.msg}). "
            "This guard sweeps every *.py under the repo root as a denylist, so it "
            "sees files pytest's own testpaths allowlist never reaches. Fix the "
            "file, or -- if it is scratch, vendored or another branch's work and "
            "does not belong in the sweep -- add its top-level directory to _SKIP "
            "in every repo_tests guard that sweeps, the way .claude and .worktrees "
            "already are. Do not silence this by skipping the file: a file the "
            "sweep cannot read is not a file the sweep has cleared (#14985)."
        ) from exc


# scope-walk: statements reachable at import time (class bodies run), __main__ guard filtered as it descends
def _exit_calls(tree: ast.Module, *, guarded: bool) -> list[tuple[str, int]]:
    """Interpreter-killing statements reachable at import time.

    ``guarded=True`` inverts the walk and returns the ones *inside* a
    ``__main__`` block instead, which is what proves the exemption branch is
    live rather than merely written down.
    """
    found: list[tuple[str, int]] = []
    stack: list[ast.AST] = [node for node in tree.body if is_main_guard(node) is guarded]
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            stack.extend(enclosing_parts(node))  # decorators and defaults run at import; the body does not
            continue
        if not guarded and is_main_guard(node):
            continue
        if isinstance(node, ast.Raise):
            raised = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
            if isinstance(raised, ast.Name) and raised.id == "SystemExit":
                found.append(("raise SystemExit", node.lineno))
        if isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            if name in _EXIT_NAMES:
                found.append((ast.unparse(node)[:60], node.lineno))
        stack.extend(ast.iter_child_nodes(node))
    return found


def _collectable_modules(root: Path = _REPO_ROOT) -> list[Path]:
    patterns = _python_file_patterns(root)
    if not patterns:
        return []
    return sorted(
        path
        for path in tracked_paths_under(root, "*.py")
        if not _SKIP.intersection(path.relative_to(root).parts) and _matches(path, patterns)
    )


#: MEASURED 2026-09-27 against this tree: 2730 collectable modules
#: (2527 on 2026-09-19; the 203 since then crossed `growth=200`, so the floor is
#: ratcheted up rather than letting growth's own headroom silently absorb it --
#: per this guard's own rule, as #17108 did at 2316 -> 2527). `growth=200`
#: absorbs ordinary test-file growth; `skips=0` because nothing here is
#: dropped as unreadable -- `_parse_module` fails loudly instead of skipping
#: (see its own docstring).
REACH = declare(
    "collectable-modules-inert-on-import",
    discover=_collectable_modules,
    growth=200,
    skips=0,
    what="modules matching pytest's python_files patterns",
)


def test_the_population_is_large_enough_for_this_to_mean_anything() -> None:
    """An empty sweep reports a clean tree. Assert the subject is present."""
    REACH.examined(_REPO_ROOT)


def test_the_exemption_branch_has_live_subjects() -> None:
    """`__main__`-guarded exits must exist, or the exemption is untested.

    An allowance nothing exercises is an allowance nobody has checked. If this
    ever reaches zero, the walk that skips `__main__` blocks could be doing
    anything at all and every test here would still pass.
    """
    guarded = [path for path in _collectable_modules() if _exit_calls(_parse_module(path), guarded=True)]
    assert len(guarded) >= _MIN_GUARDED_EXITS, (
        f"only {len(guarded)} test-named modules exit from inside a __main__ guard "
        f"(expected at least {_MIN_GUARDED_EXITS}) — the exemption is now untested"
    )


def test_no_test_named_module_exits_the_interpreter_at_import_time() -> None:
    """#14917's first acceptance criterion, over the whole repository."""
    offenders = {
        str(path.relative_to(_REPO_ROOT)): _exit_calls(_parse_module(path), guarded=False)
        for path in _collectable_modules()
    }
    offenders = {name: calls for name, calls in offenders.items() if calls}
    detail = "\n".join(
        f"  {name}: " + ", ".join(f"{call} (line {line})" for call, line in calls)
        for name, calls in sorted(offenders.items())
    )
    assert not offenders, (
        f"{len(offenders)} module(s) matching pytest's python_files patterns exit "
        f"the interpreter at import time:\n{detail}\n"
        "pytest imports these during collection, so this is not a failing test — it "
        "is INTERNALERROR: SystemExit, which kills the entire session and every "
        "other module in the shard. Move the body behind a main() function and an "
        '`if __name__ == "__main__":` guard, or rename the file out of the '
        "test_* namespace if it is not a test (#14917)."
    )


def test_the_detector_catches_a_planted_exit_and_spares_a_guarded_one() -> None:
    """Self-test: a checker that has stopped detecting reports a false PASS.

    The banned spelling is assembled at runtime so this module does not trip
    its own rule — a fixture quoting a pattern is still an instance of it.
    """
    call = "sys." + "exit" + "(0)"
    fatal = parse_cache.parse("import sys\nprint('hi')\n" + call + "\n")
    assert _exit_calls(fatal, guarded=False), "the detector missed a bare module-level exit"
    in_class = parse_cache.parse("import sys\nclass C:\n    " + call + "\n")
    assert _exit_calls(in_class, guarded=False), "a class body runs at import"
    in_default = parse_cache.parse("import sys\ndef f(x=" + call + "):\n    pass\n")
    assert _exit_calls(in_default, guarded=False), "a default is evaluated at import"

    inert = parse_cache.parse(
        'import sys\n\n\ndef main():\n    return 0\n\n\nif __name__ == "__main__":\n    ' + call + "\n"
    )
    assert not _exit_calls(inert, guarded=False), (
        "a __main__-guarded exit was reported — that spelling is correct and "
        "flagging it would get this guard disabled"
    )
    assert _exit_calls(inert, guarded=True), "the guarded-exit walk found nothing to exempt"

    nested = parse_cache.parse("import sys\n\n\ndef teardown():\n    " + call + "\n")
    assert not _exit_calls(
        nested, guarded=False
    ), "an exit inside a function body was reported — pytest never runs it on import"


def test_an_unparseable_swept_file_fails_loudly_instead_of_reading_as_clean() -> None:
    """The sweep is a denylist from the repo root, so it meets stray files.

    One must never be skipped: a file the walk could not read is not a file the
    walk cleared, and dropping it silently is the under-reporting this guard
    exists to catch. It has to fail, name the file and say what to do about it.

    The probe is written under a ``_SKIP``ped directory so no concurrently
    running sweep can pick it up while it exists.
    """
    scratch = _REPO_ROOT / "__pycache__"
    scratch.mkdir(exist_ok=True)
    stray = scratch / "unparseable_inert_probe_test.py"
    stray.write_text("from a-b.c import (\n", encoding="utf-8")
    try:
        with pytest.raises(AssertionError) as raised:
            _parse_module(stray)
    finally:
        stray.unlink()

    message = str(raised.value)
    assert "unparseable_inert_probe_test.py" in message, "the failure must name the file"
    assert "_SKIP" in message, "the failure must say how to exclude a file on purpose"


def test_the_harness_directory_is_out_of_the_sweep(tmp_path: Path) -> None:
    """A tracked test module under ``.claude`` is skipped, and the same module elsewhere is swept.

    Agent worktrees are checked out under the harness directory and hold other
    branches' work in progress, which is not always parseable Python. pytest's
    testpaths allowlist never reaches there, so nothing under it is collectable
    and nothing under it is this sweep's subject.
    """
    assert ".claude" in _SKIP, "the harness directory must be excluded by name, not by luck"

    root = make_repo(tmp_path)
    (root / "pytest.ini").write_text("[pytest]\npython_files = *_test.py\n", encoding="utf-8")
    probe, control = (root / parent / "probe_test.py" for parent in (".claude", "pkg"))
    for module in (probe, control):
        module.parent.mkdir()
        module.write_text("from a-b.c import (\n", encoding="utf-8")
    git(root, "add", "-f", ".")

    assert _collectable_modules(root) == [control], "_SKIP is not being applied to the tracked files"
