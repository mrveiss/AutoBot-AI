# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A test must not exercise a symbol that conftest replaced with a MagicMock (#23531).

``autobot-backend/conftest.py`` installs stub modules into ``sys.modules`` for the
whole session. ``from llm_shared.adapters.registry import AdapterRegistry`` then
binds a ``MagicMock``, and an assertion over mock results (``all(r is first)``
over one ``return_value``) passes without running any real code.

Detection rule, from runtime state and not a hand-kept list:

1. STUB MODULE: a ``types.ModuleType`` in ``sys.modules`` (as conftest and the
   collected test files left it) that carries ``__autobot_stub__`` (set by
   ``make_pkg_stub``) or has no real ``__file__`` in its ``__dict__``.
2. MOCK SYMBOL: a name in that module's ``__dict__`` whose value is a MagicMock.
3. OFFENDER: a test file under ``autobot-backend`` with ``from M import S`` or
   ``import M`` (then ``M.S`` used) at ANY depth where M is a stub and S a mock
   symbol, unless the file displaced the stub itself: an earlier
   ``sys.modules.pop(...)`` / ``del sys.modules[...]`` in the same file. By the
   time the guard runs, that file's import has bound the real module, and
   rule 1 no longer sees a stub. The textual check keeps the verdict stable when
   the guard runs in a session that did not collect that file.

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

from autobot_shared.logging_manager import get_logger
from tools.lint import _parse_cache as parse_cache

logger = get_logger(__name__)

_BACKEND = Path(__file__).resolve().parents[1]
_SKIP_DIRS = frozenset({".venv", "node_modules", "__pycache__", ".git", "site-packages"})


def mock_symbols_by_stub_module() -> dict[str, frozenset[str]]:
    """``{module name: names bound to a MagicMock}`` for every stub in ``sys.modules``."""
    found: dict[str, frozenset[str]] = {}
    for name, mod in list(sys.modules.items()):
        if not isinstance(mod, types.ModuleType):
            continue
        attrs = vars(mod)
        if not (attrs.get("__autobot_stub__") or not attrs.get("__file__")):
            continue
        mocks = frozenset(k for k, v in attrs.items() if isinstance(v, NonCallableMock))
        if mocks:
            found[name] = mocks
    return found


def _is_sys_modules(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "modules"
        and isinstance(node.value, ast.Name)
        and node.value.id == "sys"
    )


def _displacement_lines(tree: ast.AST) -> list[int]:
    """Line numbers of ``sys.modules.pop(...)`` calls and ``del sys.modules[...]``."""
    lines = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "pop" and _is_sys_modules(node.func.value):
                lines.append(node.lineno)
        elif isinstance(node, ast.Delete):
            if any(isinstance(t, ast.Subscript) and _is_sys_modules(t.value) for t in node.targets):
                lines.append(node.lineno)
    return lines


def _dotted(node: ast.AST) -> str | None:
    """``a.b.c`` for a Name/Attribute chain, else None."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    return ".".join([node.id, *reversed(parts)])


def _plain_imports(tree: ast.AST, stubs: dict[str, frozenset[str]]) -> dict[str, str]:
    """``{dotted prefix used in code: stub module}`` for ``import M`` / ``import M as a``."""
    bound = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in stubs:
                    bound[alias.asname or alias.name] = alias.name
    return bound


def _from_import_hits(tree: ast.AST, stubs: dict[str, frozenset[str]]) -> list[tuple[int, str, str]]:
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module in stubs:
            hits.extend((node.lineno, node.module, a.name) for a in node.names if a.name in stubs[node.module])
    return hits


def _attribute_hits(tree: ast.AST, stubs: dict[str, frozenset[str]]) -> list[tuple[int, str, str]]:
    bound = _plain_imports(tree, stubs)
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            prefix = _dotted(node.value)
            module = bound.get(prefix) if prefix else None
            if module and node.attr in stubs[module]:
                hits.append((node.lineno, module, node.attr))
    return hits


def find_vacuous_imports(source: str, stubs: dict[str, frozenset[str]]) -> list[tuple[int, str, str]]:
    """``(line, module, symbol)`` for each mock symbol *source* imports or reads off a stub."""
    tree = parse_cache.parse(source)
    hits = _from_import_hits(tree, stubs) + _attribute_hits(tree, stubs)
    displaced = _displacement_lines(tree)
    return sorted(h for h in hits if not any(line < h[0] for line in displaced))


def _test_files() -> list[Path]:
    paths = set(_BACKEND.rglob("test_*.py")) | set(_BACKEND.rglob("*_test.py"))
    return sorted(p for p in paths if not _SKIP_DIRS & set(p.relative_to(_BACKEND).parts))


# --- control cases: the rule must fire on an offender and stay quiet on clean code -----------

_SYNTHETIC_STUBS = {"fake_pkg.registry": frozenset({"Registry"})}


def test_control_synthetic_offender_is_flagged() -> None:
    nested = "def test_x():\n    from fake_pkg.registry import Registry\n    Registry()\n"
    plain = "import fake_pkg.registry as reg\n\ndef test_x():\n    reg.Registry()\n"
    assert find_vacuous_imports(nested, _SYNTHETIC_STUBS) == [(2, "fake_pkg.registry", "Registry")]
    assert find_vacuous_imports(plain, _SYNTHETIC_STUBS) == [(4, "fake_pkg.registry", "Registry")]


def test_control_clean_sources_are_not_flagged() -> None:
    other_symbol = "from fake_pkg.registry import helper\n"
    other_module = "from fake_pkg.other import Registry\n"
    displaced = "import sys\nsys.modules.pop('fake_pkg.registry', None)\nfrom fake_pkg.registry import Registry\n"
    for source in (other_symbol, other_module, displaced):
        assert find_vacuous_imports(source, _SYNTHETIC_STUBS) == [], source


def test_control_stub_discovery_sees_a_marked_stub() -> None:
    name = "_vacuity_probe_23531"
    probe = types.ModuleType(name)
    probe.__autobot_stub__ = True
    probe.Thing = NonCallableMock()
    probe.real_value = 3
    sys.modules[name] = probe
    try:
        assert mock_symbols_by_stub_module()[name] == frozenset({"Thing"})
    finally:
        del sys.modules[name]


# --- the guard ----------------------------------------------------------------------------------


def test_no_test_file_imports_a_conftest_mock_symbol() -> None:
    """Fails for every test file that binds a conftest MagicMock stand-in."""
    stubs = mock_symbols_by_stub_module()
    assert stubs, "no stub modules found in sys.modules: the guard would pass vacuously"
    offenders = []
    for path in _test_files():
        try:
            source = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise AssertionError(f"cannot read {path}: {exc}") from exc
        for line, module, symbol in find_vacuous_imports(source, stubs):
            offenders.append(f"{path.relative_to(_BACKEND)}:{line} imports {module}.{symbol} (MagicMock stub)")
    logger.info("scanned %d test files against %d stub modules", len(_test_files()), len(stubs))
    assert not offenders, "tests bind conftest MagicMock stand-ins, so they prove nothing:\n" + "\n".join(offenders)
