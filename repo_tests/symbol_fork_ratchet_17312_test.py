# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The symbol-fork ratchet, and the boundary it depends on (#17312).

`check_symbol_forks.py` answers a question the duplication guard cannot: how
many modules bind one name at module level. These tests exist because a ratchet
baseline cannot, on its own, distinguish "the tree contains N" from "the
detector can see N" (`RATCHET_BASELINES.md`).

So they pin three different things:

  1. the boundary, so it cannot drift silently (rule 2);
  2. the population, re-derived independently and compared as a SET (rules 3-5);
  3. a positive control, so "no new clusters" cannot mean "did not look".
"""

from __future__ import annotations

import ast
import json
import sys
from collections import defaultdict
from pathlib import Path

import pytest
from repo_tests._paths import repo_root

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache

# #15925: one canonical spelling of the repo root. Re-deriving it from
# __file__ here would be a fork of exactly the kind this test's subject exists
# to find -- the guard caught it, which is the system working.
_REPO_ROOT = repo_root()
sys.path.insert(0, str(_REPO_ROOT / "tools" / "lint"))

import check_symbol_forks as detector  # noqa: E402
from _scan_helpers import tracked_paths  # noqa: E402

BASELINE = json.loads((_REPO_ROOT / "repo_tests" / "symbol_fork_baseline.json").read_text(encoding="utf-8"))


def test_the_sweep_has_a_reach_floor_not_a_findings_floor() -> None:
    """A guard's vacuity floor binds to REACH, never to the number of findings.

    "0 new clusters" is meaningless if the enumeration collapsed, and a
    findings-based floor cannot tell a clean tree from a broken walk. The floor
    is on files PARSED (CodeRabbit).
    """
    listed = detector.fork_scan_files()
    _clusters, parsed = detector.find_clusters(listed)
    assert detector.MIN_FILES_PARSED >= 1000, "a floor this low would not detect a collapse"
    assert parsed >= detector.MIN_FILES_PARSED, (
        f"the sweep PARSED {parsed} of {len(listed)} listed files, under its own declared "
        f"floor of {detector.MIN_FILES_PARSED} — either the sweep broke or the floor is wrong"
    )
    # The floor must sit under the parsed population, not under the listed one:
    # binding it to `len(listed)` would clear even if in_population filtered
    # everything out (CodeRabbit).
    assert detector.MIN_FILES_PARSED < parsed <= len(listed)


def test_a_collapsed_sweep_refuses_to_give_a_verdict(monkeypatch, capsys) -> None:
    """Contrast control for the floor: it must actually fire, not just exist."""
    monkeypatch.setattr(detector, "fork_scan_files", lambda: [Path("only.py")])
    assert detector.main([]) == 2, "a collapsed sweep must not return pass or fail"
    assert "sweep collapsed" in capsys.readouterr().err


def test_an_unparsable_file_is_not_counted_as_reach(tmp_path, monkeypatch) -> None:
    """`None` means could-not-read; `[]` means read-and-found-nothing.

    Conflating them would let a tree of unparsable files clear the floor.
    """
    (tmp_path / "broken.py").write_text("def (:\n", encoding="utf-8")
    (tmp_path / "fine.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setattr(detector, "_REPO_ROOT", tmp_path)
    assert detector.definitions_in(Path("broken.py")) is None
    assert detector.definitions_in(Path("fine.py")) == []
    _clusters, parsed = detector.find_clusters([Path("broken.py"), Path("fine.py")])
    assert parsed == 1, "only the parsable file counts toward reach"


def test_a_stale_baseline_entry_fails_the_default_check(monkeypatch, capsys) -> None:
    """Shrink-only AND bidirectional: a stale entry fails as loudly as a new one.

    `--audit-baseline` only REPORTED staleness. The default path accepted it, so
    a baseline could keep an entry for duplication that was already gone — dead
    policy that silently tolerates whatever takes that name next (CodeRabbit).
    """
    real = detector.load_baseline()
    monkeypatch.setattr(detector, "load_baseline", lambda: real | {"ANameNobodyDefinesTwice"})
    assert detector.main([]) == 1, "a stale baseline entry must fail the default check"
    assert "no longer fork clusters" in capsys.readouterr().out


def test_the_baseline_states_its_boundary() -> None:
    """Rule 1: the number must carry its predicate where the reader meets it."""
    boundary = BASELINE["_boundary"]
    for required in ("MODULE-LEVEL", "test files", "FLOOR", "check_symbol_forks.py"):
        assert required in boundary, f"baseline boundary no longer states {required!r}"
    assert "BIDIRECTIONAL" in BASELINE["_contract"], "the contract must state both directions"
    assert "fails just as loudly" in BASELINE["_contract"]


def test_the_boundary_constants_match_what_the_baseline_describes() -> None:
    """Rule 2: a stated boundary that drifts silently is a stale comment."""
    boundary = BASELINE["_boundary"]
    for root in detector.ROOTS:
        assert root in boundary, f"root {root} is scanned but absent from the stated boundary"
    for part in detector.EXCLUDED_PARTS:
        assert part in boundary, f"excluded dir {part} is not declared in the baseline"
    for name in detector.EXCLUDED_NAMES:
        assert name in boundary, f"excluded name {name} is not declared in the baseline"


def test_route_handlers_are_excluded_and_the_exclusion_is_load_bearing() -> None:
    """Without this, the loudest clusters are endpoints and real forks are buried.

    The first run of this detector reported `list_providers` (10), `test_connection`
    (8) and `get_status` (7) at the top. All were FastAPI handlers in separate
    routers -- normal design, not forks.
    """
    handler = parse_cache.parse("@router.get('/x')\ndef test_connection():\n    pass\n").body[0]
    plain = parse_cache.parse("def test_connection():\n    pass\n").body[0]
    assert detector.is_route_handler(handler)
    assert not detector.is_route_handler(plain)


@pytest.mark.parametrize(
    "source,expected",
    [
        ("@app.post('/x')\ndef f():\n    pass\n", True),
        ("@api_router.put('/x')\ndef f():\n    pass\n", True),
        ("@functools.cache\ndef f():\n    pass\n", False),
        ("@staticmethod\ndef f():\n    pass\n", False),
    ],
)
def test_route_handler_detection_does_not_overreach(source: str, expected: bool) -> None:
    """An over-broad exclusion silently shrinks the population it is measuring."""
    assert detector.is_route_handler(parse_cache.parse(source).body[0]) is expected


def _subclasses_shared_namesake(cls: ast.ClassDef, origin: dict[str, tuple[str, str]]) -> bool:
    """Control's own reading of "binds the shared definition": same-named base from autobot_shared."""
    for base in cls.bases:
        text = ast.unparse(base)
        head, _, tail = text.partition(".")
        module, original = origin.get(head, ("", ""))
        if not module.startswith("autobot_shared"):
            continue
        # `from m import X as Y` then Y; or `from pkg import mod as m` then m.X
        if (tail == "" and original == cls.name) or (tail == cls.name and original != cls.name):
            return True
        if tail == cls.name and original == "":
            return True
    return False


def _independent_population() -> set[str]:
    """Rule 3-5: a second derivation that replicates the PREDICATE, exemptions included.

    Deliberately ad hoc and shaped differently from the detector -- it walks
    `git ls-files` output with its own filtering and its own AST pass. It must
    reproduce every exemption, or it answers a looser question and reports the
    answer as though it were the same one.
    """
    # ENUMERATION is delegated to `tracked_paths`; everything after it is
    # independent. That split is deliberate, because two repo rules meet here:
    #
    #   #15926 forbids a new direct `git ls-files` in repo_tests/ — strict
    #   equality, shrink-only, remedy stated as "route it through
    #   tracked_paths". There is no exemption mechanism.
    #
    #   RATCHET_BASELINES rule 3 says the second derivation must be ad hoc,
    #   because independence is the property doing the work.
    #
    # Resolved by scoping independence to what THIS detector implements: the
    # population filter, the module-level extraction, the route-handler
    # exclusion and the grouping are all re-derived here by hand. Only the git
    # enumeration is shared, and that layer has its own guard (#15926) plus
    # `tracked_paths`' own tests, so a bug there is caught elsewhere rather
    # than being invisible to both.
    #
    # The cost is real and worth naming: the 41 clusters this cross-check
    # originally caught were hidden by a hand-written `<root>/**/*.py`
    # pathspec — an enumeration bug. That class is no longer covered here. It
    # is covered by the detector no longer hand-writing a pathspec at all.
    listed = tracked_paths(
        _REPO_ROOT,
        "autobot-backend",
        "autobot-slm-backend",
        "autobot_shared",
        "autobot-npu-worker",
        "autobot-tts-worker",
        "autobot-browser-worker",
        "autobot-infrastructure",
        "scripts",
        "tools",
        "pipeline-scripts",
        "repo_tests",
    )
    out = [rel for rel in listed if rel.endswith(".py")]

    seen: dict[str, set[str]] = defaultdict(set)
    banned_dirs = {"__pycache__", "node_modules", "venv", ".venv", "migrations", "alembic"}
    banned_names = {"main", "upgrade", "downgrade", "migrate"}
    for rel in out:
        if not rel.endswith(".py"):
            continue
        parts = rel.split("/")
        base = parts[-1]
        if banned_dirs & set(parts):
            continue
        if is_test_filename(base, include_js=False) or "tests" in parts:
            continue
        # repo_tests/**/fixtures/ is detector test input that redefines one name on purpose (#18101).
        if parts[0] == "repo_tests" and "fixtures" in parts:
            continue
        try:
            tree = parse_cache.parse((_REPO_ROOT / rel).read_text(encoding="utf-8"))
        except (SyntaxError, OSError):
            continue
        body = tree.body
        # local alias -> (module, original name); `import a.b as c` maps c -> (a.b, "")
        origin: dict[str, tuple[str, str]] = {}
        for node in body:
            if isinstance(node, ast.ImportFrom) and node.module:
                for a in node.names:
                    origin[a.asname or a.name] = (node.module, a.name)
            elif isinstance(node, ast.Import):
                for a in node.names:
                    origin[a.asname or a.name] = (a.name, "")
        for stmt in body:
            if not isinstance(stmt, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            # `pytest_*` is a hook name pytest dictates, repeated by every plugin module (#18101).
            if stmt.name.startswith(("_", "pytest_")) or stmt.name in banned_names:
                continue
            decorated = any(
                isinstance(getattr(d, "func", d), ast.Attribute)
                and isinstance(getattr(d, "func", d).value, ast.Name)
                and getattr(d, "func", d).value.id in {"router", "app", "api_router"}
                for d in stmt.decorator_list
            )
            if decorated:
                continue
            if isinstance(stmt, ast.ClassDef) and _subclasses_shared_namesake(stmt, origin):
                continue
            seen[stmt.name].add(rel)
    return {name for name, files in seen.items() if len(files) > 1}


def test_the_population_matches_an_independent_derivation() -> None:
    """Rule 4: compare SETS, not counts — two implementations can agree on a total."""
    mine = set(detector.find_clusters(detector.fork_scan_files())[0])
    theirs = _independent_population()
    only_detector = sorted(mine - theirs)
    only_control = sorted(theirs - mine)
    assert (
        not only_detector and not only_control
    ), f"populations disagree — detector-only: {only_detector[:10]}, control-only: {only_control[:10]}"


def test_the_detector_finds_a_planted_fork(tmp_path, monkeypatch) -> None:
    """Positive control. With the real tree clean of NEW clusters, a pass proves nothing."""
    # Bodies must differ in STATEMENT COUNT, not merely in text: `drifted` is a
    # statement-count heuristic, and an earlier fixture used `pass` vs `x = 1`
    # -- one statement each -- so it asserted drift against a detector that
    # could not possibly report it.
    (tmp_path / "a.py").write_text("class Widget:\n    pass\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("class Widget:\n    x = 1\n    y = 2\n    z = 3\n", encoding="utf-8")
    monkeypatch.setattr(detector, "_REPO_ROOT", tmp_path)
    clusters, parsed = detector.find_clusters([Path("a.py"), Path("b.py")])
    assert parsed == 2, "both fixture files must parse, or the cluster below proves nothing"
    assert "Widget" in clusters, "the detector cannot see a two-file fork it is pointed at"
    assert clusters["Widget"].drifted, "differing bodies should read as drifted"


def _plant(tmp_path, monkeypatch, files: dict[str, str]) -> dict:
    """Write *files* under tmp_path, point the detector at it, and return the clusters it finds."""
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    monkeypatch.setattr(detector, "_REPO_ROOT", tmp_path)
    return detector.find_clusters([Path(rel) for rel in files])[0]


def test_a_pytest_hook_name_is_not_a_fork_in_helpers_but_an_ordinary_duplicate_is(tmp_path, monkeypatch) -> None:
    """Contrast for `FORK_HOOK_PREFIX`: non-conftest helpers, so the filename filter is not the cause."""
    hook, plain = "def pytest_configure(config):\n    pass\n", "def shared_name():\n    pass\n"
    clusters = _plant(tmp_path, monkeypatch, {"a/helpers.py": hook + plain, "b/helpers.py": hook + plain})
    assert "pytest_configure" not in clusters, "a pytest hook name dictated by pytest is not a fork"
    assert "shared_name" in clusters, "the same two files must still cluster an ordinary duplicate name"


def test_repo_tests_fixtures_are_out_of_the_population_but_a_fixtures_dir_elsewhere_is_counted(
    tmp_path, monkeypatch
) -> None:
    """Contrast for the `repo_tests/**/fixtures/` exclusion: the same duplicate counts outside `repo_tests`."""
    dup = "def shared_name():\n    pass\n"
    excluded = _plant(tmp_path, monkeypatch, {"repo_tests/x/fixtures/a.py": dup, "repo_tests/x/fixtures/b.py": dup})
    assert "shared_name" not in excluded, "repo_tests fixtures redefine a name on purpose and are not counted"
    counted = _plant(tmp_path, monkeypatch, {"tools/fixtures/a.py": dup, "tools/fixtures/b.py": dup})
    assert "shared_name" in counted, "a fixtures/ directory outside repo_tests holds real code and stays counted"


def test_a_single_definition_is_not_a_cluster(tmp_path, monkeypatch) -> None:
    """Negative control: the detector must not report a name defined once."""
    (tmp_path / "only.py").write_text("class Solo:\n    pass\n", encoding="utf-8")
    monkeypatch.setattr(detector, "_REPO_ROOT", tmp_path)
    assert detector.find_clusters([Path("only.py")])[0] == {}


def _effective_clusters() -> dict:
    """Live clusters minus those fully covered by the recorded exceptions (#18688)."""
    raw = detector.find_clusters(detector.fork_scan_files())[0]
    effective, problems = detector.apply_exceptions(raw, detector.load_exceptions())
    assert not problems, problems
    return effective


def test_no_new_fork_clusters() -> None:
    """The ratchet itself. A new name here means a new concept fork landed."""
    current = set(_effective_clusters())
    new = sorted(current - set(BASELINE["clusters"]))
    assert not new, (
        f"{len(new)} new fork cluster(s): {new[:10]}. "
        "Give the new concept its own name, or extend the existing definition (#17312)."
    )


def _stale_entries(current: set[str], baseline: list[str]) -> list[str]:
    """Baseline names that are no longer a fork cluster in *current*."""
    return sorted(set(baseline) - current)


def test_no_stale_baseline_entries() -> None:
    """The other direction of the ratchet, against the REAL tree (#18088).

    `test_a_stale_baseline_entry_fails_the_default_check` proves the detector can
    see staleness on a monkeypatched baseline; nothing ran that check against the
    tree itself, and no workflow runs the CLI. So `RBACMiddleware` and
    `require_all_permissions` stayed listed after #18159 removed their second
    definition, tolerating whatever took those names next.
    """
    current = set(_effective_clusters())
    assert _stale_entries(current, ["ANameNobodyDefinesTwice"]) == [
        "ANameNobodyDefinesTwice"
    ], "contrast: a name that is not a cluster must read as stale, or a pass below proves nothing"
    assert _stale_entries(current, sorted(current)) == [], "contrast: the live population is never stale"
    stale = _stale_entries(current, BASELINE["clusters"])
    assert not stale, (
        f"{len(stale)} baseline entry(ies) are no longer fork clusters: {stale[:10]}. "
        "Delete them from repo_tests/symbol_fork_baseline.json — the list only shrinks (#17312)."
    )
