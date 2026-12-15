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
from repo_tests.root_constant_single_source_18101_test import bound_hops, is_root_climb, module_depths

from autobot_shared.testfile_names import is_test_filename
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

_BODY_DEFERRED = (
    "DEFERRED (#18101): counts the root off its own depth inside this function; convertible to project_root(), but "
    "the file is outside the PR (A) file set. Delete the entry with the conversion"
)
_BODY_TEST_SUPPORT = (
    "TEST-SUPPORT (#18101): a helper under tests/ that counts the root off its own depth inside this function; "
    "outside the PR (A) file set, converts to project_root() in the follow-up"
)

#: (path, function name) -> why a function may still climb from `__file__` to the root inside its BODY (an
#: assignment, a return value or a default; see `body_climbs`). Shrink-only, counted in `_EXEMPT_CEILING`.
BODY_EXEMPT: dict[tuple[str, str], str] = {
    ("pipeline-scripts/check_dependency_floors.py", "main"): (
        "BARE-SCRIPT: stdlib-only dependency checker that imports nothing from the repo except its sibling "
        "report module, so it never has autobot_shared on sys.path; its own depth is the only anchor (--root overrides)"
    ),
    ("autobot-backend/benchmarks/benchmark_belief_state.py", "_bootstrap"): _BODY_DEFERRED,
    ("autobot-backend/benchmarks/benchmark_belief_state.py", "main"): _BODY_DEFERRED,
    ("autobot-backend/knowledge/bulk.py", "_get_backup_dir"): _BODY_DEFERRED,
    ("autobot-backend/operator_dashboard/gmail_service.py", "__init__"): _BODY_DEFERRED,
    ("autobot-backend/prompt_manager.py", "__init__"): _BODY_DEFERRED,
    ("autobot-backend/services/knowledge/synthesis_schema_loader.py", "load_synthesis_schema"): _BODY_DEFERRED,
    ("autobot-backend/services/permission_matcher.py", "_load_rules"): _BODY_DEFERRED,
    ("autobot-slm-backend/services/service_orchestrator.py", "_load_env"): _BODY_DEFERRED,
    ("autobot_shared/redis_management/config.py", "__post_init__"): _BODY_DEFERRED,
    ("autobot_shared/tls.py", "_project_ca_fallback"): _BODY_DEFERRED,
    ("autobot_shared/tls.py", "resolve_redis_mtls_paths"): _BODY_DEFERRED,
    ("autobot-slm-backend/tests/_bi_dashboard_loader.py", "_stub_monitoring"): _BODY_TEST_SUPPORT,
    ("autobot-slm-backend/tests/api/_real_auth_import.py", "load_real_auth"): _BODY_TEST_SUPPORT,
}

#: Frozen total of the three ledgers (path-level, named and body), exactly their sum. Lower it when an entry goes.
_EXEMPT_CEILING = 16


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


def _own_nodes(fn: ast.AST) -> list[ast.AST]:
    """Every node of *fn* that is not inside a nested function (that one is judged as its own function)."""
    out: list[ast.AST] = []
    stack = list(ast.iter_child_nodes(fn))
    while stack:
        node = stack.pop()
        out.append(node)
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            stack.extend(ast.iter_child_nodes(node))
    return out


def body_climbs(source: str, rel: str) -> list[str]:
    """Functions that climb from `__file__` to the repository root anywhere in their own body.

    The single-return and the census-name detectors both miss `root = Path(__file__).resolve().parents[1]` in the
    middle of a `main()`: not the only statement, not named like a resolver. Any assignment, return value, default
    or argument that is a climb landing on the root is the same depth read again (#18101 AC2). A function that asks
    the canonical resolver is skipped: the climb there is an argument to it.
    """
    found, seed = [], module_depths(source)
    for fn in ast.walk(parse_cache.parse(source)):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or _calls_canonical(fn):
            continue
        nodes = _own_nodes(fn)
        depths = bound_hops([n for n in nodes if isinstance(n, ast.Assign)], seed)
        if any(is_root_climb(n, rel, depths) for n in nodes):
            found.append(fn.name)
    return found


@pytest.mark.parametrize(
    ("label", "rel", "source", "expected"),
    [
        (
            "known-bad: assign in the middle of a function",
            "tools/lint/c.py",
            "def main():\n    x = 1\n    r = Path(__file__).resolve().parents[2]\n    return r / 'a'\n",
            ["main"],
        ),
        (
            "known-bad: a default",
            "scripts/c.py",
            "def f(root=Path(__file__).resolve().parents[1]):\n    return root\n",
            ["f"],
        ),
        (
            "known-bad: a climb through a local alias",
            "autobot-backend/utils/c.py",
            "def f():\n    here = Path(__file__).resolve()\n    return here.parents[2] / 'x'\n",
            ["f"],
        ),
        (
            "known-bad: dirname chain argument",
            "scripts/c.py",
            "def f():\n    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))\n",
            ["f"],
        ),
        (
            "known-good: delegating",
            "scripts/c.py",
            "def f():\n    return git_repo_root(Path(__file__).resolve().parent)\n",
            [],
        ),
        (
            "known-good: canonical call elsewhere in the body",
            "scripts/c.py",
            "def f():\n    a = project_root()\n    return Path(__file__).parents[1], a\n",
            [],
        ),
        (
            "known-good: lands below the root (the module's own package)",
            "autobot-backend/utils/c.py",
            "def f():\n    return Path(__file__).resolve().parent.parent / 'static'\n",
            [],
        ),
        (
            "known-good: a single hop",
            "scripts/c.py",
            "def f():\n    return Path(__file__).resolve().parent / 'x'\n",
            [],
        ),
        ("known-good: not from __file__", "scripts/c.py", "def f(p):\n    return p.parents[1]\n", []),
        (
            "a nested function is its own function",
            "scripts/c.py",
            "def outer():\n    def inner():\n        return Path(__file__).parents[1]\n    return inner\n",
            ["inner"],
        ),
    ],
)
def test_the_body_detector_has_known_bad_and_known_good_controls(
    label: str, rel: str, source: str, expected: list[str]
) -> None:
    assert body_climbs(source, rel) == expected, label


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


@functools.lru_cache(maxsize=1)
def _detected_body() -> frozenset[tuple[str, str]]:
    """(path, function) pairs that climb to the root inside their body; real test filenames are out of scope."""
    found = set()
    for rel in REACH.examined(repo_root()):
        if rel == _CANONICAL_HOME or is_test_filename(rel.rsplit("/", 1)[-1]):
            continue
        text = (repo_root() / rel).read_text(encoding="utf-8")
        if "__file__" in text:
            found.update((rel, name) for name in body_climbs(text, rel))
    return frozenset(found)


def test_no_function_climbs_to_the_root_in_its_body_outside_the_ledger() -> None:
    new = sorted(_detected_body() - set(BODY_EXEMPT) - set(NAMED_EXEMPT))
    assert not new, (
        f"#18101 AC2: {new} climb from `__file__` to the repository root inside the function. Call "
        "`autobot_shared.paths.project_root()` (a lint hook: `_scan_helpers.project_root`), or add a reasoned "
        "BODY_EXEMPT entry if the file genuinely cannot import it; the ledger only shrinks."
    )


def test_every_body_exemption_still_matches_and_says_why() -> None:
    stale = sorted(set(BODY_EXEMPT) - _detected_body())
    assert not stale, f"#18101: body exemptions that no longer match a root climb; delete them: {stale}"
    assert all(reason.strip() for reason in BODY_EXEMPT.values()), "an exemption without a reason"
    assert not set(BODY_EXEMPT) & set(NAMED_EXEMPT), "a function is in both the body and the named ledger"


def test_every_named_exemption_still_matches_and_the_ledger_only_shrinks() -> None:
    stale = sorted(set(NAMED_EXEMPT) - _detected_named())
    assert not stale, f"#18101: named exemptions that no longer match; delete them: {stale}"
    assert all(reason.strip() for reason in NAMED_EXEMPT.values()), "an exemption without a reason"
    total = len(EXEMPT) + len(NAMED_EXEMPT) + len(BODY_EXEMPT)
    assert total <= _EXEMPT_CEILING, "the exemption ledgers may only shrink"
    assert total == _EXEMPT_CEILING, f"lower _EXEMPT_CEILING to {total}: an entry went"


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
    "autobot-backend/api/_video_providers_loader.py": lambda f: f.resolve().parents[2],
    "autobot-backend/api/codebase_analytics/duplicate_detector.py": lambda f: f.resolve().parents[3],
    "autobot-backend/api/codebase_analytics/endpoints/environment.py": lambda f: f.resolve().parents[4],
    "autobot-backend/utils/error_catalog.py": lambda f: f.resolve().parents[2],
    "autobot-backend/testkit/tts_worker_template.py": lambda f: f.resolve().parents[2],
    "pipeline-scripts/check_env_var_registry.py": lambda f: f.resolve().parents[1],
    "scripts/scope_box_artefact_drift.py": lambda f: f.resolve().parent.parent,
    "tools/lint/check_ansible_free_form_args.py": lambda f: f.resolve().parents[2],
    "tools/lint/check_decorator_order.py": lambda f: f.resolve().parents[2],
    "tools/lint/check_destructive_migration_marker.py": lambda f: f.resolve().parents[2],
    "tools/lint/check_git_toplevel_env_scrubbed.py": lambda f: f.resolve().parents[2],
    "tools/lint/check_git_write_env_scrubbed.py": lambda f: f.resolve().parents[2],
    "tools/lint/check_no_blocking_io_in_async.py": lambda f: f.resolve().parents[2],
    "tools/lint/check_no_root_clutter.py": lambda f: f.resolve().parents[2],
    "tools/lint/check_response_models.py": lambda f: f.resolve().parents[2],
}


@pytest.mark.parametrize("rel", sorted(_CONVERTED))
def test_a_converted_site_resolves_to_the_path_it_resolved_to_before(rel: str) -> None:
    from autobot_shared.paths import git_repo_root, project_root

    old = _CONVERTED[rel](repo_root() / rel)
    assert git_repo_root(old).resolve() == old
    assert project_root().resolve() == old
    text = (repo_root() / rel).read_text(encoding="utf-8")
    assert depth_resolvers(text) == []
    assert body_climbs(text, rel) == [], "a converted site climbs to the root again inside a function"
