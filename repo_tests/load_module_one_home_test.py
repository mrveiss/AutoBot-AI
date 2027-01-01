# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A function named ``_load_module`` must say why it is its own loader; a new bare copy fails (#22192).

Twenty-odd test files each carried their own ``def _load_module`` around ``spec_from_file_location``.
They differed in four choices (register in ``sys.modules``, restore afterwards, source loader,
``__package__``), which are now the parameters of ``load_module_from_path``.

A function named ``_load_module`` is allowed only when its docstring opens with ``Own loader:`` and
gives the one-line reason it cannot call the shared one (it stubs imports around the load, or
returns something other than the module). A wrapper that only adds setup around the shared loader is
named for what it adds, not ``_load_module``. There is no baseline and no list: zero undocumented copies.

Scope: this checks the NAME ``_load_module`` only. Other by-path loaders under other names (``_load``,
``_load_real_module``, ...) are a wider class tracked in #23510 and are not judged here.
"""

from __future__ import annotations

import ast

from repo_tests._paths import repo_root
from repo_tests._reach import declare

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_NAME = "_load_module"
_OWN_LOADER_MARK = "Own loader:"
_HOME = "autobot_shared/testkit/module_loader.py"


def _live_paths(root) -> list[str]:
    try:
        return list(tracked_paths(root, "*.py"))
    except EmptyEnumeration:
        return []


REACH = declare(
    "load-module-one-home-22192",
    discover=_live_paths,
    growth=300,
    what="tracked Python files swept for an undocumented _load_module copy (#22192)",
)


def undocumented_copies(source: str) -> list[int]:
    """Line of every ``_load_module`` definition whose docstring does not open with the ``Own loader:`` reason."""
    found = []
    for node in ast.walk(parse_cache.parse(source)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == _NAME:
            doc = ast.get_docstring(node) or ""
            if not doc.startswith(_OWN_LOADER_MARK) or not doc.split("\n", 1)[0][len(_OWN_LOADER_MARK) :].strip():
                found.append(node.lineno)
    return found


def scan(root, paths) -> tuple[dict[str, list[int]], list[str], int]:
    """``(offenders, unreadable or unparsable files, files read)``; a file that cannot be judged fails closed."""
    offenders, failures, read = {}, [], 0
    for rel in paths:
        try:
            source = (root / rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            failures.append(f"{rel}: unreadable ({type(exc).__name__})")
            continue
        read += 1
        if _NAME not in source:
            continue
        try:
            lines = undocumented_copies(source)
        except SyntaxError as exc:
            failures.append(f"{rel}: does not parse ({exc.msg}, line {exc.lineno})")
            continue
        if lines:
            offenders[rel] = lines
    return offenders, failures, read


def test_no_undocumented_load_module_copy_exists() -> None:
    root = repo_root()
    offenders, failures, read = scan(root, REACH.examined(root))
    REACH.completed(read, root)
    assert failures == [], "files the sweep could not judge:\n" + "\n".join(failures)
    assert offenders == {}, (
        f"`def {_NAME}` without an `{_OWN_LOADER_MARK} <reason>` docstring (file: lines): {offenders}. "
        "Call `autobot_shared.testkit.module_loader.load_module_from_path` instead (#22192)."
    )


_PRODUCTION_ROOTS = (
    "autobot-backend/",
    "autobot-browser-worker/",
    "autobot-infrastructure/",
    "autobot-npu-worker/",
    "autobot-slm-backend/",
    "autobot-tts-worker/",
    "autobot_shared/",
    "plugins/",
)
_TEST_DIRS = frozenset({"tests", "testkit", "fixtures"})


def is_production(rel: str) -> bool:
    """Product code. Exempt: tests, test support (a test directory, or ``test_support`` in the name), ``tools/``."""
    *parents, name = rel.split("/")
    is_test = is_test_filename(name) or "test_support" in name or not _TEST_DIRS.isdisjoint(parents)
    return rel.startswith(_PRODUCTION_ROOTS) and not is_test


def imports_of_testkit(source: str) -> list[int]:
    """Lines that import a ``testkit`` package or something from it, at any depth of the module."""
    found = []
    for node in ast.walk(parse_cache.parse(source)):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or "", *(alias.name for alias in node.names)]
        else:
            continue
        if any("testkit" in name.split(".") for name in names):
            found.append(node.lineno)
    return found


def test_no_production_module_imports_a_testkit() -> None:
    """#23581: a testkit may load a module a second time, and the double-load guard does not look inside it."""
    root = repo_root()
    sources = {rel: root / rel for rel in REACH.examined(root) if is_production(rel)}
    assert all(any(rel.startswith(tree) for rel in sources) for tree in _PRODUCTION_ROOTS), "a tree was not read"
    texts = {rel: path.read_text(encoding="utf-8") for rel, path in sources.items()}
    offenders = {rel: lines for rel, text in texts.items() if "testkit" in text and (lines := imports_of_testkit(text))}
    assert offenders == {}, f"test support imported by product code (file: lines): {offenders}"


def test_the_testkit_rule_fires_on_product_code_only() -> None:
    planted = "import os\ndef f():\n    from autobot_shared.testkit.module_loader import load_module_from_path\n"
    assert imports_of_testkit(planted) == [3]
    assert imports_of_testkit("from testkit import x\nimport a.testkit.b\nfrom a import testkit\n") == [1, 2, 3]
    assert imports_of_testkit('"""See testkit."""\nfrom testkits import x\n') == []
    assert is_production("autobot-backend/services/x.py") and is_production("autobot_shared/x.py")
    exempt = ("autobot-backend/x_test.py", "autobot_shared/testkit/x.py", "autobot-backend/a_test_support_1.py")
    assert not any(map(is_production, (*exempt, "autobot-slm-backend/tests/helpers.py", "tools/lint/x.py")))


def test_the_shared_home_exists_and_exports_the_loader() -> None:
    tree = parse_cache.parse((repo_root() / _HOME).read_text(encoding="utf-8"))
    assert "load_module_from_path" in {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}


def test_a_planted_copy_is_matched() -> None:
    assert undocumented_copies("def _load_module():\n    return 1\n") == [1]
    assert undocumented_copies("class T:\n    def _load_module(self):\n        '''Load it.'''\n") == [2]
    assert undocumented_copies("async def _load_module():\n    pass\n") == [1]


def test_a_documented_own_loader_and_other_names_are_not_matched() -> None:
    assert undocumented_copies('def _load_module():\n    """Own loader: stubs the heavy imports."""\n') == []
    assert undocumented_copies("def load_module_from_path():\n    pass\n") == []
    assert undocumented_copies('def _load_module():\n    """Own loader:"""\n') == [1], "a mark without a reason"
