# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No function re-derives the repository root from its own file depth (#18101).

`autobot_shared.paths` owns root resolution: `project_root()` for the configured or installed
tree, `git_repo_root(start)` for callers that go on to run `git ls-files`. A function whose whole
body is `Path(__file__).resolve().parents[N]` is the same answer re-derived, and it is the
fragile form: the depth encodes the file's position, so moving the file silently moves "root".

The detector is name-agnostic. The census behind #18101 found six names for the one concept, and
a name-keyed detector would have missed the seventh.

Exemptions are a ledger, not a waiver. Each carries a reason; each is re-derived from the tree
by the detector itself, so an entry that no longer matches (the file converted, moved, or its
resolver deleted) fails here instead of lingering as an unexplained exemption.
"""

from __future__ import annotations

import ast
import functools
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_ROOTS = (
    "autobot-backend",
    "autobot-slm-backend",
    "autobot_shared",
    "pipeline-scripts",
    "repo_tests",
    "scripts",
    "tools",
)

#: lint hooks run as a bare script from the repo root, before any `autobot_shared` import path
#: exists; their own `sys.path` bootstrap is the same depth read once (the #11761 precedent).
_BARE_SCRIPT = (
    "standalone lint hook: invoked as a bare script, autobot_shared is not on sys.path until "
    "this file bootstraps it (#11761, #15914); converting would need the very depth it removes"
)

#: path -> why a depth-based resolver may remain. Every value must be non-empty.
EXEMPT: dict[str, str] = {
    "tools/lint/check_extension_import_boundaries.py": _BARE_SCRIPT,
}

#: The six names the #18101 census found for the one concept. A function under one of them may not
#: climb from `__file__` or walk for `.git` in ANY shape, not only the single-return form above.
ROOT_NAMES = frozenset(
    {"repo_root", "_repo_root", "project_root", "resolve_project_root", "get_project_root", "_get_project_root"}
)

#: The canonical home of the resolvers: `resolve_project_root` and `project_root` ARE the one resolver,
#: so the name-keyed scan does not apply to this file. Exempt by path, and only because of what it is.
_CANONICAL_HOME = "autobot_shared/paths.py"

#: (path, function name) -> why that one definition may still resolve for itself. Keyed per definition so
#: another root-named function in the same file is still caught. Shrink-only: see `_EXEMPT_CEILING`.
NAMED_EXEMPT: dict[tuple[str, str], str] = {
    ("tools/lint/check_extension_import_boundaries.py", "_repo_root"): _BARE_SCRIPT,
}

#: Frozen total of both ledgers. Lower it when an entry goes; never raise it.
_EXEMPT_CEILING = 2


def _mentions_file(node: ast.AST) -> bool:
    return any(isinstance(n, ast.Name) and n.id == "__file__" for n in ast.walk(node))


def _ends_in_a_climb(node: ast.AST) -> bool:
    """True when the returned value IS a depth climb, not a call that merely receives one.

    Unwraps `.resolve()`-style method calls and `Path(...)`/`str(...)` wrappers,
    then asks whether what is left is `.parents[N]` or `.parent`. `git_repo_root(<file>.parent)`
    passes a climb as an argument and is the canonical form, so it must not match.
    """
    while True:
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr != "Path":
            node = node.func.value
        elif isinstance(node, ast.Call) and node.args and _is_path_wrapper(node.func):
            node = node.args[0]
        else:
            break
    if isinstance(node, ast.Subscript):
        return isinstance(node.value, ast.Attribute) and node.value.attr == "parents"
    return isinstance(node, ast.Attribute) and node.attr == "parent"


def _is_path_wrapper(func: ast.AST) -> bool:
    name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
    return name in {"Path", "str", "PurePath"}


def depth_resolvers(source: str) -> list[str]:
    """Names of functions whose single return climbs from `__file__` by depth."""
    found = []
    for fn in ast.walk(parse_cache.parse(source)):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        body = [s for s in fn.body if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))]
        if len(body) == 1 and isinstance(body[0], ast.Return) and body[0].value is not None:
            if _mentions_file(body[0].value) and _ends_in_a_climb(body[0].value):
                found.append(fn.name)
    return found


_CANONICAL_CALLS = frozenset({"git_repo_root", "project_root", "resolve_project_root"})


def _calls_canonical(fn: ast.AST) -> bool:
    """True when the function asks `autobot_shared.paths`; any climb in it is only an argument."""
    for n in ast.walk(fn):
        if isinstance(n, ast.Call):
            name = n.func.id if isinstance(n.func, ast.Name) else getattr(n.func, "attr", "")
            if name in _CANONICAL_CALLS:
                return True
    return False


def _climbs_or_walks(fn: ast.AST) -> bool:
    """True when the function body climbs from `__file__`, uses `dirname`, or probes `.git`."""
    if _calls_canonical(fn):
        return False
    for n in ast.walk(fn):
        if isinstance(n, ast.Constant) and n.value == ".git":
            return True
        if isinstance(n, ast.Attribute) and n.attr == "dirname":
            return True
        if isinstance(n, ast.Subscript) and isinstance(n.value, ast.Attribute) and n.value.attr == "parents":
            return _mentions_file(n)
        if isinstance(n, ast.Attribute) and n.attr == "parent" and _mentions_file(n):
            return True
    return False


def named_resolvers(source: str) -> list[str]:
    """Root-named functions that resolve a root themselves instead of delegating."""
    return [
        fn.name
        for fn in ast.walk(parse_cache.parse(source))
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and fn.name in ROOT_NAMES and _climbs_or_walks(fn)
    ]


@pytest.mark.parametrize(
    ("label", "source", "expected"),
    [
        (
            "known-bad: named, depth",
            "def _repo_root():\n    return Path(__file__).resolve().parents[4]\n",
            ["_repo_root"],
        ),
        (
            "known-bad: named, marker walk",
            "def repo_root(p):\n    return [q for q in p.parents if (q / '.git').exists()][0]\n",
            ["repo_root"],
        ),
        (
            "known-bad: named, dirname",
            "def project_root():\n    return os.path.dirname(os.path.dirname(__file__))\n",
            ["project_root"],
        ),
        ("named, delegating", "def project_root():\n    return git_repo_root(Path(__file__).resolve().parent)\n", []),
        ("unnamed climb is the other detector's", "def anything():\n    return Path(__file__).parents[1]\n", []),
    ],
)
def test_the_name_keyed_detector_has_a_known_bad_control(label: str, source: str, expected: list[str]) -> None:
    assert named_resolvers(source) == expected, label


@pytest.mark.parametrize(
    ("label", "source", "expected"),
    [
        ("parents depth", "def r():\n    return Path(__file__).resolve().parents[2]\n", ["r"]),
        ("parent chain", "def anything():\n    return Path(__file__).resolve().parent.parent\n", ["anything"]),
        ("docstring first", 'def r():\n    """doc"""\n    return pathlib.Path(__file__).parents[1]\n', ["r"]),
        ("delegating", "def r():\n    return git_repo_root(Path(__file__).resolve().parent)\n", []),
        ("canonical", "def r():\n    return project_root()\n", []),
        (
            "a path under the root is not the root",
            'def r():\n    return Path(__file__).resolve().parents[2] / "main.py"\n',
            [],
        ),
        ("component dir not climbed", "def r():\n    return Path(__file__).resolve()\n", []),
        ("not from __file__", "def r(p):\n    return p.parents[1]\n", []),
    ],
)
def test_the_detector_tells_a_depth_resolver_from_a_delegating_one(
    label: str, source: str, expected: list[str]
) -> None:
    assert depth_resolvers(source) == expected, label


def _population(root: Path) -> list[str]:
    try:
        tracked = tracked_paths(root, *_ROOTS)
    except EmptyEnumeration:
        return []
    return [rel for rel in tracked if rel.endswith(".py")]


REACH = declare(
    "root-resolver-depth-scan",
    discover=_population,
    what="tracked python",
    roots=_ROOTS,
    growth=300,
)


@functools.lru_cache(maxsize=1)
def _detected() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for rel in REACH.examined(repo_root()):
        names = depth_resolvers((repo_root() / rel).read_text(encoding="utf-8"))
        if names:
            out[rel] = names
    return out


def test_no_new_depth_based_root_resolver() -> None:
    new = sorted(set(_detected()) - set(EXEMPT))
    assert not new, (
        f"#18101: {new} derive the repo root from their own file depth. Call "
        "`autobot_shared.paths.git_repo_root(Path(__file__).resolve().parent)` (or `project_root()`), "
        "or add a reasoned entry to EXEMPT if the file genuinely cannot import autobot_shared."
    )


@functools.lru_cache(maxsize=1)
def _detected_named() -> frozenset[tuple[str, str]]:
    found = set()
    for rel in REACH.examined(repo_root()):
        if rel == _CANONICAL_HOME:
            continue
        found.update((rel, name) for name in named_resolvers((repo_root() / rel).read_text(encoding="utf-8")))
    return frozenset(found)


def test_no_new_root_named_function_resolves_its_own_root() -> None:
    new = sorted(_detected_named() - set(NAMED_EXEMPT))
    assert not new, f"#18101: {new} hand-roll a root under a census name; delegate to `autobot_shared.paths`."


def test_every_named_exemption_still_matches_and_the_ledger_only_shrinks() -> None:
    stale = sorted(set(NAMED_EXEMPT) - _detected_named())
    assert not stale, f"#18101: named exemptions that no longer match; delete them: {stale}"
    assert all(reason.strip() for reason in NAMED_EXEMPT.values()), "an exemption without a reason"
    assert len(EXEMPT) + len(NAMED_EXEMPT) <= _EXEMPT_CEILING, "the exemption ledgers may only shrink"


def test_the_canonical_definitions_are_not_flagged() -> None:
    source = (repo_root() / _CANONICAL_HOME).read_text(encoding="utf-8")
    defined = {n.name for n in ast.walk(parse_cache.parse(source)) if isinstance(n, ast.FunctionDef)}
    assert {"resolve_project_root", "project_root"} <= defined, "the canonical home lost a canonical name"
    assert named_resolvers(source) == [], "the canonical resolvers must not be flagged as hand-rolled"


def test_every_exemption_still_matches_and_says_why() -> None:
    stale = sorted(set(EXEMPT) - set(_detected()))
    assert not stale, f"#18101: exemptions that no longer match a depth resolver; delete them: {stale}"
    assert all(reason.strip() for reason in EXEMPT.values()), "an exemption without a reason"


#: Converted sites: file -> the depth expression it used to evaluate, as a function of its own path.
#: Each must still land on the directory the canonical call names, from the file's real location.
_CONVERTED = {
    "autobot-backend/workers/audit_tasks.py": lambda f: f.resolve().parent.parent.parent,
    "autobot-backend/api/codebase_analytics/frontend_call_scanner_comments_test.py": lambda f: f.resolve().parents[3],
    "repo_tests/secret_access_check_is_wired_16982_test.py": lambda f: f.resolve().parents[1],
    "autobot-backend/api/codebase_analytics/endpoints/shared.py": lambda f: f.resolve().parents[4],
}


@pytest.mark.parametrize("rel", sorted(_CONVERTED))
def test_a_converted_site_resolves_to_the_path_it_resolved_to_before(rel: str) -> None:
    from autobot_shared.paths import git_repo_root, project_root

    old = _CONVERTED[rel](repo_root() / rel)
    assert git_repo_root(old).resolve() == old
    assert project_root().resolve() == old
    assert depth_resolvers((repo_root() / rel).read_text(encoding="utf-8")) == []
