# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A test must not exercise a symbol that conftest replaced with a MagicMock (#23531).

``autobot-backend/conftest.py`` installs stub modules into ``sys.modules`` for the
whole session. ``from llm_shared.adapters.registry import AdapterRegistry`` then
binds a ``MagicMock``, and an assertion over mock results (``all(r is first)``
over one ``return_value``) passes without running any real code.

Detection rule, resolved at runtime and not from a hand-kept list:

1. For every ``from M import S`` (any nesting depth) in a test file under
   ``autobot-backend``, where M is in ``sys.modules`` as conftest and the collected
   test files left it: ``getattr(sys.modules[M], S, None)`` is a MagicMock. This
   covers both stub kinds, an explicit attribute and the catch-all
   ``__getattr__`` of ``make_pkg_stub``.
2. ``import M [as a]`` then ``a.S`` (or ``M.S``) is judged the same way.
3. A hit on M is dropped when the same file EARLIER pops or deletes
   ``sys.modules[M]``: directly, or through a Name that a tuple/list literal
   containing M was assigned to. A pop of another module does not drop it.

There is no allowlist. Fix an offender by loading the real module privately
(``llm_shared/cache_xxhash_bytes_test.py``, ``tests/test_singleton_thread_safety.py``)
or by scoping the stub.
"""

from __future__ import annotations

import ast
import sys
import types
from pathlib import Path
from unittest.mock import NonCallableMock

import pytest

from autobot_shared.logging_manager import get_logger
from tools.lint import _parse_cache as parse_cache

logger = get_logger(__name__)

_BACKEND = Path(__file__).resolve().parents[1]
_SKIP_DIRS = frozenset({".venv", "node_modules", "__pycache__", ".git", "site-packages"})


def _is_mock_symbol(module: str, symbol: str) -> bool:
    """True when ``from module import symbol`` would bind a MagicMock right now."""
    mod = sys.modules.get(module)
    if not isinstance(mod, types.ModuleType):
        return False
    try:
        return isinstance(getattr(mod, symbol, None), NonCallableMock)
    except Exception as exc:  # a stub's __getattr__ may import a submodule that fails
        logger.debug("cannot resolve %s.%s: %s", module, symbol, exc)
        return False


def _is_sys_modules(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "modules"
        and isinstance(node.value, ast.Name)
        and node.value.id == "sys"
    )


def _string_literals(node: ast.AST) -> set[str]:
    return {n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)}


def _name_literals(tree: ast.AST) -> dict[str, set[str]]:
    """``{variable: strings in the tuple/list literal assigned to it}``."""
    found: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        value = getattr(node, "value", None)
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(value, (ast.Tuple, ast.List)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    found.setdefault(target.id, set()).update(_string_literals(value))
    return found


def _popped_modules(arg: ast.AST, literals: dict[str, set[str]]) -> set[str]:
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return {arg.value}
    return literals.get(arg.id, set()) if isinstance(arg, ast.Name) else set()


def _displacements(tree: ast.AST) -> list[tuple[int, set[str]]]:
    """``(line, modules)`` for ``sys.modules.pop(x)`` calls and ``del sys.modules[x]``."""
    literals = _name_literals(tree)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args:
            if node.func.attr == "pop" and _is_sys_modules(node.func.value):
                found.append((node.lineno, _popped_modules(node.args[0], literals)))
        elif isinstance(node, ast.Delete):
            for t in node.targets:
                if isinstance(t, ast.Subscript) and _is_sys_modules(t.value):
                    found.append((node.lineno, _popped_modules(t.slice, literals)))
    return found


def _dotted(node: ast.AST) -> str | None:
    """``a.b.c`` for a Name/Attribute chain, else None."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    return ".".join([node.id, *reversed(parts)])


def _plain_imports(tree: ast.AST) -> dict[str, str]:
    """``{name used in code: module}`` for ``import M`` / ``import M as a``."""
    bound = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                bound[alias.asname or alias.name] = alias.name
    return bound


def _from_import_hits(tree: ast.AST) -> list[tuple[int, str, str]]:
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            hits.extend((node.lineno, node.module, a.name) for a in node.names)
    return hits


def _attribute_hits(tree: ast.AST) -> list[tuple[int, str, str]]:
    bound = _plain_imports(tree)
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            prefix = _dotted(node.value)
            if prefix in bound:
                hits.append((node.lineno, bound[prefix], node.attr))
    return hits


def find_vacuous_imports(source: str) -> list[tuple[int, str, str]]:
    """``(line, module, symbol)`` for each import in *source* that resolves to a MagicMock now."""
    tree = parse_cache.parse(source)
    displaced = _displacements(tree)
    hits = [h for h in _from_import_hits(tree) + _attribute_hits(tree) if _is_mock_symbol(h[1], h[2])]
    return sorted(h for h in hits if not any(line < h[0] and h[1] in mods for line, mods in displaced))


def _test_files() -> list[Path]:
    paths = set(_BACKEND.rglob("test_*.py")) | set(_BACKEND.rglob("*_test.py"))
    return sorted(p for p in paths if not _SKIP_DIRS & set(p.relative_to(_BACKEND).parts))


# --- control cases: the rule must fire on an offender and stay quiet on clean code -----------

_PROBE = "_vacuity_probe_23531"


@pytest.fixture
def probe_stub():
    """A stub exactly like make_pkg_stub's: the mock comes from ``__getattr__``, not ``__dict__``."""
    mod = types.ModuleType(_PROBE)
    mod.__getattr__ = lambda attr: NonCallableMock()  # type: ignore[attr-defined]
    mod.real_value = 3
    sys.modules[_PROBE] = mod
    yield mod
    del sys.modules[_PROBE]


def test_control_synthetic_offender_is_flagged(probe_stub) -> None:
    nested = f"def test_x():\n    from {_PROBE} import Registry\n    Registry()\n"
    plain = f"import {_PROBE} as reg\n\ndef test_x():\n    reg.Registry()\n"
    assert find_vacuous_imports(nested) == [(2, _PROBE, "Registry")]
    assert find_vacuous_imports(plain) == [(4, _PROBE, "Registry")]


def test_control_clean_sources_are_not_flagged(probe_stub) -> None:
    real_symbol = f"from {_PROBE} import real_value\n"
    other_module = "from os.path import join\n"
    displaced = f"import sys\nsys.modules.pop('{_PROBE}', None)\nfrom {_PROBE} import Registry\n"
    via_tuple = (
        f"import sys\n_N = ('x', '{_PROBE}')\nfor n in _N:\n    sys.modules.pop(n, None)\n" f"from {_PROBE} import R\n"
    )
    for source in (real_symbol, other_module, displaced, via_tuple):
        assert find_vacuous_imports(source) == [], source


def test_control_pop_of_another_module_does_not_drop_the_hit(probe_stub) -> None:
    other_pop = f"import sys\nsys.modules.pop('some.other.module', None)\nfrom {_PROBE} import Registry\n"
    other_tuple = f"import sys\n_N = ('a.b',)\nfor n in _N:\n    sys.modules.pop(n)\nfrom {_PROBE} import R\n"
    assert find_vacuous_imports(other_pop) == [(3, _PROBE, "Registry")]
    assert find_vacuous_imports(other_tuple) == [(5, _PROBE, "R")]


# --- the guard ----------------------------------------------------------------------------------


def test_no_test_file_imports_a_conftest_mock_symbol() -> None:
    """Fails for every test file that binds a conftest MagicMock stand-in."""
    files = _test_files()
    offenders = []
    for path in files:
        source = path.read_text(encoding="utf-8")
        for line, module, symbol in find_vacuous_imports(source):
            offenders.append(f"{path.relative_to(_BACKEND)}:{line} imports {module}.{symbol} (MagicMock)")
    logger.info("scanned %d test files, %d offenders", len(files), len(offenders))
    assert files, "no test files found: the guard would pass vacuously"
    assert not offenders, "tests bind conftest MagicMock stand-ins, so they prove nothing:\n" + "\n".join(offenders)
