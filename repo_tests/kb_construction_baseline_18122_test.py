#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#18122 (S3) -- independent `KnowledgeBase(` constructions, asserted and shrink-only.

`knowledge_factory` is the one creator: it builds the instance, initialises it and
publishes it to both stores. Every other `KnowledgeBase()` is a second instance that is
never published, frequently never initialised, and invisible to `peek_knowledge_base()`.
This pins the current population so a new one cannot appear quietly and so draining one is
a deliberate edit here. The baseline only shrinks (slices S4..n drain it).

Matching is by AST on call nodes whose callee resolves to the class defined in
`knowledge/_composed.py` (exported by `knowledge`, re-exported by `knowledge_base`), or that
take the class as a factory or argument (`lazy_singleton(KnowledgeBase)`, `factory=KnowledgeBase`);
type checks and patch specs do not. A docstring mention, `MockKnowledgeBase`, and a same-named class from another module are not
that class. Decision on the last: a locally defined `class KnowledgeBase` outside the
defining module shadows the name, so its bare calls do NOT count. Simple assignment aliases
(`cls = KnowledgeBase; cls()`) are followed when every assignment to the name is the class.

Scope (`_SEARCH_ROOTS`): every tracked non-test Python code tree, not only `autobot-backend/`.
The operator scripts and the embedded MCP tool under `autobot-infrastructure/` put the backend
on `sys.path` and `from knowledge_base import KnowledgeBase`, so they build the same class; the
scripts are separate processes that cannot share the backend's published instance. Files matched
by `_is_test_path` are out of scope in every root, except a `__main__` script under a `scripts/`
tree: it is run by an operator whatever its name is. Reach is declared (`REACH`), not hand-floored.
"""

from __future__ import annotations

import ast
import functools
from pathlib import Path
from typing import NamedTuple

import pytest
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

CANONICAL_CREATOR = "autobot-backend/knowledge_factory.py"
#: Where the class is defined; inside it the bare name is the class itself.
DEFINER = "autobot-backend/knowledge/_composed.py"
#: Modules a caller imports the class from (matched on the dotted suffix, so relative
#: and package-prefixed forms resolve too).
_SOURCES = ("knowledge", "knowledge._composed", "knowledge_base")
#: Every tracked non-test Python tree that can import the backend class (#18122 review). The
#: backend is on `sys.path` for the scripts and the MCP tool via `from knowledge_base import
#: KnowledgeBase`, so `autobot-infrastructure/` is in scope; the rest are listed so a first
#: construction in any code tree is seen instead of silently out of reach. Excluded: `repo_tests/`
#: (this guard's own fixtures), `docs/`, `site/` and `.claude/` (not product code).
_SEARCH_ROOTS = (
    "autobot-backend/",
    "autobot-infrastructure/",
    "autobot-slm-backend/",
    "autobot_shared/",
    "autobot-npu-worker/",
    "autobot-tts-worker/",
    "autobot-browser-worker/",
    "tools/",
    "scripts/",
    "pipeline-scripts/",
    "plugins/",
    "libs/",
    "debug/",
)
_TEST_DIRS = frozenset({"tests", "testing", "testkit"})

#: Callees that take the class without ever constructing it.
_NOT_FACTORY_CALLS = frozenset(
    "isinstance issubclass hasattr getattr setattr cast dir vars signature getsource create_autospec patch object".split()
)
_SPEC_KEYWORDS = frozenset({"spec", "spec_set", "autospec"})
#: Their first positional argument is the spec.
_MOCK_CONSTRUCTORS = frozenset("Mock MagicMock AsyncMock NonCallableMock NonCallableMagicMock PropertyMock".split())

#: Owner decision #18122 D6: these sites never drain. A reason is permanent only by being listed
#: in `PERMANENT_SITES`, not by how its text starts.
PERMANENT_SITES = frozenset({"autobot-backend/tasks/knowledge_tasks.py"})
_PERM = "PERMANENT (owner decision #18122 D6)"
_DRAIN = "drain"
_SCRIPT = f"{_DRAIN} (S4+): standalone script process, cannot share the backend singleton; use knowledge_factory"
#: path -> (count, reason). SHRINK-ONLY. `PERMANENT_SITES` entries are owner-decided exceptions
#: that never drain; every other entry is debt for a later slice.
BASELINE: dict[str, tuple[int, str]] = {
    "autobot-backend/tasks/knowledge_tasks.py": (
        1,
        f"{_PERM}: builds its KB inside its own event loop in a worker process; cannot share the app instance",
    ),
    # autobot-infrastructure: one-shot operator scripts are separate processes that cannot share
    # the backend's published singleton; they drain by calling `get_knowledge_base_async()`.
}


def _is_test_path(rel: str) -> bool:
    """Decided on REPO-RELATIVE parts only (#18972: absolute paths blind worktrees)."""
    *dirs, name = rel.split("/")
    return is_test_filename(name, include_js=False) or bool(_TEST_DIRS & set(dirs))


def _is_main_check(node: ast.stmt) -> bool:
    test = node.test if isinstance(node, ast.If) else None
    if not isinstance(test, ast.Compare) or not isinstance(test.left, ast.Name):
        return False
    return test.left.id == "__name__" and getattr(test.comparators[0], "value", None) == "__main__"


def _in_scope(root: Path, rel: str) -> bool:
    """Non-test files, and `__main__` scripts under `scripts/` however they are named."""
    if not _is_test_path(rel):
        return True
    if "scripts" not in rel.split("/")[:-1]:
        return False
    try:
        tree = parse_cache.parse((root / rel).read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return True  # kept, so the scan reports it as lost reach
    return any(map(_is_main_check, tree.body))


def _from_source(module: str | None) -> bool:
    mod = (module or "").lstrip(".")
    return any(mod == s or mod.endswith("." + s) for s in _SOURCES)


def _is_class_ref(value: ast.expr, classes: set[str], modules: set[str]) -> bool:
    """True when *value* is the class itself: a bound name or `<module>.KnowledgeBase`."""
    if isinstance(value, ast.Name):
        return value.id in classes
    if isinstance(value, ast.Attribute) and value.attr == "KnowledgeBase":
        tail = value.value.id if isinstance(value.value, ast.Name) else getattr(value.value, "attr", None)
        return tail in modules
    return False


def _add_aliases(tree: ast.Module, classes: set[str], modules: set[str]) -> None:
    """`cls = KnowledgeBase; cls()`. A flat per-file pass: a name is an alias only when EVERY
    simple assignment to it resolves to the class, so `cls = KnowledgeBase; cls = Other` is not."""
    assigns: dict[str, list[ast.expr]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    assigns.setdefault(t.id, []).append(node.value)
    for _ in range(len(assigns)):  # chains (`a = KB; b = a`) settle within len(assigns) passes
        grown = {
            n for n, vs in assigns.items() if n not in classes and all(_is_class_ref(v, classes, modules) for v in vs)
        }
        if not grown:
            return
        classes |= grown


def _bindings(tree: ast.Module, defines_it: bool) -> tuple[set[str], set[str]]:
    """(names bound to the class, names bound to a module that exports it)."""
    classes: set[str] = {"KnowledgeBase"} if defines_it else set()
    modules: set[str] = {"knowledge", "knowledge_base"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for a in node.names:
                if a.name == "KnowledgeBase" and _from_source(node.module):
                    classes.add(a.asname or a.name)
                elif a.name in _SOURCES and not (node.module or "").lstrip("."):
                    modules.add(a.asname or a.name)  # `from . import knowledge_base`
                elif _from_source(f"{(node.module or '').lstrip('.')}.{a.name}") and a.name in _SOURCES:
                    modules.add(a.asname or a.name)
        elif isinstance(node, ast.Import):
            modules |= {a.asname or a.name.split(".")[-1] for a in node.names if _from_source(a.name)}
        elif isinstance(node, ast.ClassDef) and node.name == "KnowledgeBase" and not defines_it:
            classes.discard("KnowledgeBase")  # a same-named class from elsewhere shadows it
    _add_aliases(tree, classes, modules)
    return classes, modules


def _holds_class(value: ast.expr, classes: set[str], modules: set[str]) -> bool:
    """True when *value* is the class, or a list, tuple, set or dict literal that holds it at any depth."""
    if isinstance(value, ast.Starred):
        value = value.value
    if isinstance(value, (ast.List, ast.Tuple, ast.Set)):
        inner = value.elts
    elif isinstance(value, ast.Dict):
        inner = [v for v in [*value.keys, *value.values] if v is not None]
    else:
        return _is_class_ref(value, classes, modules)
    return any(_holds_class(v, classes, modules) for v in inner)


def _passes_class(call: ast.Call, classes: set[str], modules: set[str]) -> bool:
    """True when the class is handed to a call that may construct it."""
    callee = call.func.id if isinstance(call.func, ast.Name) else getattr(call.func, "attr", None)
    if callee in _NOT_FACTORY_CALLS:
        return False
    positional = call.args[1:] if callee in _MOCK_CONSTRUCTORS else call.args
    values = [*positional, *(kw.value for kw in call.keywords if kw.arg not in _SPEC_KEYWORDS)]
    return any(_holds_class(v, classes, modules) for v in values)


def _construction_lines(source: str, rel: str = "") -> list[int]:
    """Line numbers of calls that construct the real KnowledgeBase, or are given it to construct."""
    tree = parse_cache.parse(source)
    classes, modules = _bindings(tree, rel == DEFINER)
    lines = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if _is_class_ref(node.func, classes, modules) or _passes_class(node, classes, modules):
            lines.append(node.lineno)
    return sorted(lines)


def _population(root: Path) -> list[str]:
    """In-scope tracked python under `_SEARCH_ROOTS`; [] on an empty tree (declare() contract)."""
    try:
        tracked = tracked_paths(root, "*.py")
    except EmptyEnumeration:
        return []
    return [rel for rel in tracked if rel.startswith(_SEARCH_ROOTS) and _in_scope(root, rel)]


REACH = declare(
    "kb-construction-18122-scan",
    discover=_population,
    what="non-test python source and __main__ scripts",
    roots=_SEARCH_ROOTS,
    growth=300,
)


class _Scan(NamedTuple):
    sites: dict[str, tuple[int, ...]]
    files_parsed: int
    unparsable: tuple[str, ...]


@functools.lru_cache(maxsize=1)
def _scan() -> _Scan:
    root = repo_root()
    sites: dict[str, tuple[int, ...]] = {}
    bad: list[str] = []
    parsed = 0
    for rel in REACH.examined(root):
        try:
            source = (root / rel).read_text(encoding="utf-8")
            found = _construction_lines(source, rel)
        except (OSError, SyntaxError) as exc:
            bad.append(f"{rel}: {type(exc).__name__}")
            continue
        parsed += 1
        if found:
            sites[rel] = tuple(found)
    return _Scan(sites, parsed, tuple(bad))


def _live() -> dict[str, tuple[int, ...]]:
    return {k: v for k, v in _scan().sites.items() if k != CANONICAL_CREATOR}


def test_no_new_independent_knowledge_base_construction() -> None:
    over = []
    for rel, lines in sorted(_live().items()):
        allowed = BASELINE.get(rel, (0, ""))[0]
        if len(lines) > allowed:
            over.append(f"{rel}:{','.join(map(str, lines))} ({len(lines)} found, {allowed} allowed)")
    assert not over, (
        f"#18122: independent KnowledgeBase() construction: {over}. Use "
        "`knowledge_factory.get_knowledge_base_async()` (app-free) or "
        "`knowledge_factory.get_or_create_knowledge_base(app)` (with a request); a second "
        "instance is never published and may never be initialised."
    )


def test_baseline_only_shrinks() -> None:
    """A baseline entry above its live count must be lowered or removed."""
    live = _live()
    stale = [
        f"{rel}: baseline {n}, live {len(live.get(rel, ()))}"
        for rel, (n, _) in sorted(BASELINE.items())
        if len(live.get(rel, ())) < n
    ]
    assert not stale, f"#18122: drained but still baselined -- lower or delete the entry: {stale}"


def test_baseline_entries_carry_a_reason_and_the_creator_is_not_listed() -> None:
    assert CANONICAL_CREATOR not in BASELINE, "the canonical creator is always allowed, never baselined"
    assert all(n > 0 and reason for n, reason in BASELINE.values())
    assert PERMANENT_SITES == {
        "autobot-backend/tasks/knowledge_tasks.py"
    }, "permanent exceptions need an owner decision"
    assert PERMANENT_SITES <= set(BASELINE), "a permanent site must be baselined"
    assert all(BASELINE[r][1].startswith(_PERM) for r in PERMANENT_SITES), "permanent entries cite #18122 D6"
    assert not [r for r, (_, why) in BASELINE.items() if r not in PERMANENT_SITES and why.startswith(_PERM)]


_IMPORT = "from knowledge_base import KnowledgeBase\n"


@pytest.mark.parametrize(
    ("label", "source", "rel", "expected"),
    [
        ("bare call", _IMPORT + "kb = KnowledgeBase()\n", "", 1),
        ("package import", "from knowledge import KnowledgeBase\nKnowledgeBase()\n", "", 1),
        ("relative import", "from ..knowledge_base import KnowledgeBase\nKnowledgeBase()\n", "", 1),
        ("aliased import", "from knowledge import KnowledgeBase as KB\nKB()\n", "", 1),
        ("attribute form", "import knowledge_base\nknowledge_base.KnowledgeBase()\n", "", 1),
        ("attribute on package", "import knowledge\nknowledge.KnowledgeBase(x=1)\n", "", 1),
        ("module alias", "import knowledge_base as kbm\nkbm.KnowledgeBase()\n", "", 1),
        ("two calls", _IMPORT + "KnowledgeBase()\nKnowledgeBase()\n", "", 2),
        ("defining module", "class KnowledgeBase: pass\nKnowledgeBase()\n", DEFINER, 1),
        ("docstring mention", _IMPORT + '"""KnowledgeBase() is built elsewhere."""\n# KnowledgeBase()\n', "", 0),
        ("Mock class", "kb = MockKnowledgeBase()\nFakeKnowledgeBase()\n", "", 0),
        ("reference only", _IMPORT + "def f(kb: KnowledgeBase) -> None: ...\n", "", 0),
        ("same name, other module", "from other.store import KnowledgeBase\nKnowledgeBase()\n", "", 0),
        ("same name, local class", _IMPORT + "class KnowledgeBase: ...\nKnowledgeBase()\n", "", 0),
        ("assignment alias", _IMPORT + "cls = KnowledgeBase\nkb = cls()\n", "", 1),
        ("module attribute alias", "import knowledge_base as m\ncls = m.KnowledgeBase\ncls()\n", "", 1),
        ("alias chain", _IMPORT + "a = KnowledgeBase\nb = a\nb()\n", "", 1),
        ("function-local alias", _IMPORT + "def f():\n    cls = KnowledgeBase\n    return cls()\n", "", 1),
        ("alias reassigned elsewhere", _IMPORT + "cls = KnowledgeBase\ncls = dict\ncls()\n", "", 0),
        ("alias of other class", "from other.store import KnowledgeBase\ncls = KnowledgeBase\ncls()\n", "", 0),
        ("unrelated attribute", "import other\nother.KnowledgeBase()\n", "", 0),
        ("factory argument", _IMPORT + "get = lazy_singleton(KnowledgeBase)\n", "", 1),
        ("type check, not a factory", _IMPORT + "isinstance(kb, KnowledgeBase)\n", "", 0),
        ("partial", _IMPORT + "make = functools.partial(KnowledgeBase)\n", "", 1),
        ("patch of the class, not a factory", _IMPORT + 'patch.object(KnowledgeBase, "search")\n', "", 0),
        ("factory keyword", _IMPORT + "Holder(factory=KnowledgeBase)\n", "", 1),
        ("spec keyword, not a factory", _IMPORT + "MagicMock(spec=KnowledgeBase)\n", "", 0),
        ("module attribute argument", "import knowledge_base as m\nlazy_singleton(m.KnowledgeBase)\n", "", 1),
        ("autospec, not a factory", _IMPORT + "create_autospec(KnowledgeBase, instance=True)\n", "", 0),
        ("in a list argument", _IMPORT + "register([KnowledgeBase])\n", "", 1),
        ("in a tuple keyword", _IMPORT + "Holder(factories=(dict, KnowledgeBase))\n", "", 1),
        ("in a set argument", _IMPORT + "register({KnowledgeBase})\n", "", 1),
        ("a dict value, nested", _IMPORT + 'register({"kb": [KnowledgeBase]})\n', "", 1),
        ("a dict key", _IMPORT + 'register({KnowledgeBase: "kb"})\n', "", 1),
        ("starred list", _IMPORT + "register(*[KnowledgeBase])\n", "", 1),
        ("type check on a tuple", _IMPORT + "isinstance(kb, (KnowledgeBase, dict))\n", "", 0),
        ("mock spec, positional", _IMPORT + "AsyncMock(KnowledgeBase)\n", "", 0),
        ("mock side effect constructs", _IMPORT + "MagicMock(side_effect=KnowledgeBase)\n", "", 1),
    ],
)
def test_matcher_contrast_fixtures(label: str, source: str, rel: str, expected: int) -> None:
    assert len(_construction_lines(source, rel)) == expected, label


@pytest.mark.parametrize(
    ("rel", "is_test"),
    [
        ("autobot-backend/x_test.py", True),
        ("autobot-backend/test_x.py", True),
        ("autobot-backend/tests/helper.py", True),
        ("autobot-backend/knowledge/connectors/testing/h.py", True),
        ("autobot-backend/pkg/testkit/h.py", True),
        ("autobot-backend/conftest.py", True),
        ("autobot-backend/api/workflow.py", False),
        ("autobot-backend/contests/real.py", False),
    ],
)
def test_test_files_are_excluded(rel: str, is_test: bool) -> None:
    assert _is_test_path(rel) is is_test, rel


@pytest.mark.parametrize(
    ("rel", "body", "in_scope"),
    [
        ("x/scripts/test_tool.py", 'if __name__ == "__main__":\n    run()\n', True),
        ("x/scripts/test_tool.py", "def test_x(): ...\n", False),
        ("x/tests/test_tool.py", 'if __name__ == "__main__":\n    run()\n', False),
        ("x/scripts/tool.py", "run()\n", True),
    ],
)
def test_a_main_script_is_in_scope_whatever_its_name(tmp_path: Path, rel: str, body: str, in_scope: bool) -> None:
    (tmp_path / rel).parent.mkdir(parents=True)
    (tmp_path / rel).write_text(body, encoding="utf-8")
    assert _in_scope(tmp_path, rel) is in_scope


def test_the_scan_is_not_vacuous() -> None:
    """Floors bind to REACH (declared above), not to findings; parts are repo-relative."""
    scan = _scan()
    REACH.completed(scan.files_parsed)
    assert not scan.unparsable, f"lost reach, {len(scan.unparsable)} file(s): {scan.unparsable[:3]}"
    assert CANONICAL_CREATOR in scan.sites, "the matcher no longer sees the canonical creator -- it is broken"
