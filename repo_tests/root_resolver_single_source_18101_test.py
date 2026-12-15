# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No function re-derives the repository root from its own file depth (#18101).

`autobot_shared.paths` owns root resolution: `project_root()` for the configured or installed
tree, `git_repo_root(start)` for callers that go on to run `git ls-files`. A function whose whole
body is `Path(__file__).resolve().parents[N]` is the same answer re-derived, and it is the
fragile form: the depth encodes the file's position, so moving the file silently moves "root".

The detector is name-agnostic: the #18101 census found six names for the one concept. Exemptions
are a ledger, not a waiver: each carries a reason and is re-derived from the tree by the detector,
so an entry that no longer matches (converted, moved, resolver deleted) fails here.
"""

from __future__ import annotations

import ast
import functools
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._ratchet_base import keys_added_over_base
from repo_tests._reach import declare
from repo_tests.root_constant_single_source_18101_test import (
    _module_assignments,
    bound_hops,
    indexed,
    is_root_climb,
    module_depths,
    statement_climbs,
)

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_ROOTS = (
    ".github",
    "autobot-backend",
    "autobot-infrastructure",
    "autobot-slm-backend",
    "autobot_shared",
    "debug",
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

#: (path, function name) -> why a function may still climb from `__file__` to the root inside its BODY (an
#: assignment, a return value or a default; see `body_climbs`). Shrink-only, counted in `_EXEMPT_CEILING`.
BODY_EXEMPT: dict[tuple[str, str], str] = {
    ("pipeline-scripts/check_dependency_floors.py", "main"): (
        "BARE-SCRIPT: stdlib-only dependency checker that imports nothing from the repo except its sibling "
        "report module, so it never has autobot_shared on sys.path; its own depth is the only anchor (--root overrides)"
    ),
    ("autobot-backend/benchmarks/benchmark_belief_state.py", "_bootstrap"): (
        "BOOTSTRAP: run only by main(), as a bare script, to put the repo root on sys.path so autobot_shared "
        "becomes importable; project_root() lives there and needs that import first (its main() uses it afterwards)"
    ),
    ("tools/lint/check_ansible_free_form_args.py", "main"): (
        "BARE-SCRIPT: runs under the ansible-core venv interpreter, which is below the autobot_shared Python floor, "
        "so importing autobot_shared (even through _scan_helpers) would raise UnsupportedPythonError; stdlib depth only"
    ),
    ("autobot_shared/tls.py", "_project_ca_fallback"): (
        "PRESERVED-LEGACY (not a bootstrap): the unresolved depth anchor is kept on purpose. On an installed host "
        "autobot_shared is imported through the autobot-backend/autobot_shared symlink, so this lands at the "
        "backend dir; project_root() lands at the install root, which would move where certs are read and nothing "
        "proves certs exist there. Tracked in #23225"
    ),
    ("autobot_shared/redis_management/config.py", "__post_init__"): (
        "PRESERVED-LEGACY (not a bootstrap): the unresolved legacy cert_dir anchor is kept on purpose. On an "
        "installed host this lands at the backend dir through the autobot_shared symlink; project_root() lands at "
        "the install root, which would move where certs are read and nothing proves certs exist there. "
        "Tracked in #23225"
    ),
}

#: Frozen total of the three ledgers (path-level, named and body), exactly their sum. Lower it when an entry goes.
_EXEMPT_CEILING = 7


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


def _is_canonical_call(n: ast.AST) -> bool:
    if not isinstance(n, ast.Call):
        return False
    return (n.func.id if isinstance(n.func, ast.Name) else getattr(n.func, "attr", "")) in _CANONICAL_CALLS


def _calls_canonical(fn: ast.AST) -> bool:
    """True when the function asks `autobot_shared.paths`; any climb in it is only an argument."""
    return any(_is_canonical_call(n) for n in ast.walk(fn))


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


def _stmt_nodes(stmt: ast.stmt) -> list[ast.AST]:
    """The expression nodes of *stmt* itself, not of statements nested in it (those carry their own bindings)."""
    out: list[ast.AST] = []
    stack = [c for c in ast.iter_child_nodes(stmt) if not isinstance(c, ast.stmt)]
    while stack:
        node = stack.pop()
        out.append(node)
        stack.extend(c for c in ast.iter_child_nodes(node) if not isinstance(c, ast.stmt))
    return out


def _climbs_in(nodes: list[ast.AST], rel: str, depths: dict[str, int]) -> bool:
    """A root climb among *nodes*, except those that are arguments of a canonical call (the resolver's own input)."""
    args = [a for n in nodes if _is_canonical_call(n) for a in (*n.args, *(k.value for k in n.keywords))]
    skip = {id(sub) for a in args for sub in ast.walk(a)}
    return any(id(n) not in skip and is_root_climb(n, rel, depths) for n in nodes)


def _function_climbs(fn: ast.FunctionDef | ast.AsyncFunctionDef, rel: str, seed: dict[str, int]) -> bool:
    """Judge each statement by the alias bindings made BEFORE it: a later rebinding must not hide an earlier climb."""
    if _climbs_in([n for p in (fn.args, *fn.decorator_list) for n in ast.walk(p)], rel, seed):
        return True
    depths = dict(seed)
    for stmt in _module_assignments(fn.body, into_classes=True):
        if _climbs_in(_stmt_nodes(stmt), rel, depths):
            return True
        depths = bound_hops([stmt], depths)
    return False


def body_climbs(source: str, rel: str) -> list[str]:
    """Functions that climb from `__file__` to the repository root anywhere in their own body.

    The single-return and the census-name detectors both miss `root = Path(__file__).resolve().parents[1]` in the
    middle of a `main()`: not the only statement, not named like a resolver. Any assignment, return value, default
    or argument that is a climb landing on the root is the same depth read again (#18101 AC2). Only a climb that is
    an argument of a canonical call is skipped; an independent climb beside the call is still judged.
    """
    seed = module_depths(source)
    return [
        fn.name
        for fn in ast.walk(parse_cache.parse(source))
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and _function_climbs(fn, rel, seed)
    ]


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
            "known-bad: an independent climb beside a canonical call",
            "scripts/c.py",
            "def f():\n    a = project_root()\n    return Path(__file__).parents[1], a\n",
            ["f"],
        ),
        (
            "known-bad: a nested function's canonical call does not exempt the outer climb",
            "scripts/c.py",
            "def f():\n    def g():\n        return project_root()\n    return Path(__file__).parents[1]\n",
            ["f"],
        ),
        (
            "known-good: the climb is an argument of the canonical call",
            "scripts/c.py",
            "def f():\n    return git_repo_root(Path(__file__).resolve().parents[1])\n",
            [],
        ),
        (
            "known-bad: a later rebinding of the alias must not hide the earlier climb",
            "scripts/c.py",
            "def f():\n    here = Path(__file__).parent\n    result = here.parent\n    here = Path(__file__)\n"
            "    return result\n",
            ["f"],
        ),
        (
            "known-bad: a climb inside a match arm",
            "scripts/c.py",
            "def f(x):\n    match x:\n        case 1:\n            return Path(__file__).resolve().parents[1]\n",
            ["f"],
        ),
        (
            "known-bad: a climb in a function-local class body",
            "scripts/c.py",
            "def f():\n    class C:\n        R = Path(__file__).resolve().parents[1]\n    return C\n",
            ["f"],
        ),
        ("known-bad: class base", "scripts/c.py", "def f():\n    class C(Path(__file__).parents[1]): ...\n", ["f"]),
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


def test_the_body_ledger_only_shrinks_by_key_against_the_base() -> None:
    added = keys_added_over_base(
        repo_root(), "repo_tests/root_resolver_single_source_18101_test.py", "BODY_EXEMPT", BODY_EXEMPT
    )
    assert not added, f"#18101: BODY_EXEMPT entries added against the base: {added}; convert the function."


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
    "tools/lint/check_decorator_order.py": lambda f: f.resolve().parents[2],
    "tools/lint/check_destructive_migration_marker.py": lambda f: f.resolve().parents[2],
    "tools/lint/check_git_toplevel_env_scrubbed.py": lambda f: f.resolve().parents[2],
    "tools/lint/check_git_write_env_scrubbed.py": lambda f: f.resolve().parents[2],
    "tools/lint/check_no_blocking_io_in_async.py": lambda f: f.resolve().parents[2],
    "tools/lint/check_no_root_clutter.py": lambda f: f.resolve().parents[2],
    "tools/lint/check_response_models.py": lambda f: f.resolve().parents[2],
    "autobot-backend/knowledge/bulk.py": lambda f: f.resolve().parents[2],
    "autobot-backend/operator_dashboard/gmail_service.py": lambda f: f.resolve().parents[2],
    "autobot-backend/app_factory.py": lambda f: f.resolve().parents[1],
    "scripts/backfill_session_org_context.py": lambda f: f.resolve().parents[1],
    "autobot-backend/prompt_manager.py": lambda f: f.resolve().parents[1],
    "autobot-backend/services/knowledge/synthesis_schema_loader.py": lambda f: f.resolve().parents[3],
    "autobot-backend/services/permission_matcher.py": lambda f: f.resolve().parents[2],
    "autobot-slm-backend/services/service_orchestrator.py": lambda f: f.resolve().parents[2],
    "autobot-slm-backend/tests/_bi_dashboard_loader.py": lambda f: f.resolve().parents[2],
    "autobot-slm-backend/tests/api/_real_auth_import.py": lambda f: f.resolve().parents[3],
    "autobot-infrastructure/shared/scripts/claude_md_reindex_cli.py": lambda f: f.resolve().parents[3],
    "autobot-infrastructure/shared/scripts/populate_knowledge_base.py": lambda f: f.resolve().parents[3],
    "autobot-infrastructure/shared/scripts/phase_validation_system.py": lambda f: f.resolve().parents[3],
    "autobot-infrastructure/shared/scripts/generate_service_keys.py": lambda f: f.resolve().parents[3],
    "autobot-infrastructure/shared/scripts/security/mtls-migrate.py": lambda f: f.resolve().parents[4],
    "autobot-infrastructure/shared/scripts/monitoring/monitoring_backends.py": lambda f: f.resolve().parents[4],
    "autobot-infrastructure/shared/scripts/utilities/validate_chat_knowledge.py": lambda f: f.resolve().parents[4],
    "autobot-infrastructure/shared/scripts/utilities/verify_ssh_manager.py": lambda f: f.resolve().parents[4],
    "debug/capture_output.py": lambda f: f.resolve().parent.parent,
}


@pytest.mark.parametrize("rel", sorted(_CONVERTED))
def test_a_converted_site_resolves_to_the_path_it_resolved_to_before(rel: str) -> None:
    from autobot_shared.paths import git_repo_root, project_root

    site = repo_root() / rel
    old = _CONVERTED[rel](site)
    expected = site.resolve().parents[len(rel.split("/")) - 1]  # this site's own root, counted from its own depth
    assert old == expected, f"the recorded old climb for {rel} does not land on the root from its depth"
    assert git_repo_root(old).resolve() == expected
    assert project_root().resolve() == expected
    text = (repo_root() / rel).read_text(encoding="utf-8")
    assert depth_resolvers(text) == []
    assert body_climbs(text, rel) == [], "a converted site climbs to the root again inside a function"


#: One directory deep: a two-hop climb lands on the repository root. The widened statement spellings (#18101 AC2)
#: are controlled here, beside the resolver controls; each bad spelling has a contrast that stays quiet.
_STMT_ROOT = "scripts/x.py"


def _ins(expr: str) -> str:
    return f"sys.path.insert(0, {expr})\n"


_DIR = "os.path.dirname(__file__)"
_HERE = "Path(__file__).resolve()"
_CLIMB = [  # (label, source, expected): `_STMT_ROOT` is one directory deep, so two hops land on the root
    ("bad: += of a root climb", f"sys.path += [str({_HERE}.parents[1])]\n", ["sys.path+="]),
    ("good: += of the module dir", f"sys.path += [str({_HERE}.parent)]\n", []),
    ("bad: slice assignment", f"sys.path[:0] = [str({_HERE}.parents[1])]\n", ["sys.path[]="]),
    ("good: slice assignment of the module dir", f"sys.path[:0] = [str({_HERE}.parent)]\n", []),
    ("bad: attribute assignment", f"sys.path = [str({_HERE}.parents[1])] + sys.path\n", ["sys.path="]),
    ("good: attribute assignment, no climb", "sys.path = list(sys.path)\n", []),
    ("bad: join(dirname, '..')", _ins(f'os.path.join({_DIR}, "..")'), ["sys.path.insert"]),
    ("good: join(dirname, 'lib')", _ins(f'os.path.join({_DIR}, "lib")'), []),
    ("bad: (parent / '..').resolve()", _ins(f'str(({_HERE}.parent / "..").resolve())'), ["sys.path.insert"]),
    ("good: (parent / 'data').resolve()", _ins(f'str(({_HERE}.parent / "data").resolve())'), []),
]


@pytest.mark.parametrize(("label", "source", "expected"), _CLIMB)
def test_the_widened_statement_spellings_have_a_bad_and_a_good_control(
    label: str, source: str, expected: list[str]
) -> None:
    assert statement_climbs(source, _STMT_ROOT) == expected, label


def test_a_dotdot_climb_that_stops_below_the_root_is_not_flagged() -> None:
    source = _ins(f'os.path.join({_DIR}, "..")')
    assert statement_climbs(source, "autobot-backend/api/x.py") == []


def test_two_climbs_in_one_file_get_two_ledger_keys() -> None:
    source = (
        "sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'a'))\n"
        "sys.path.insert(0, str(Path(__file__).resolve().parents[1]))\n"
        "for _p in (str(Path(__file__).parents[1]),):\n    pass\n"
    )
    labels = statement_climbs(source, _STMT_ROOT)
    assert labels == ["sys.path.insert", "sys.path.insert", "for-iter"]
    assert indexed(labels) == ["sys.path.insert#1", "sys.path.insert#2", "for-iter#1"]
    assert indexed([]) == []
