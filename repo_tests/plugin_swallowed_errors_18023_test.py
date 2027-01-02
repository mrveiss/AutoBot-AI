# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No plugin, and nothing in the plugin SDK, swallows a broad error without a word (#18023)."""

from __future__ import annotations

import ast
from pathlib import Path

from repo_tests._paths import repo_root

from tools.lint._parse_cache import parse
from tools.lint._scan_helpers import tracked_paths

_ROOTS = ("plugins", "autobot_shared/plugin_sdk")
_BROAD = frozenset({"Exception", "BaseException"})
#: 60 Python files when this was written; far fewer means the scan lost a root.
_MIN_FILES = 40


def _is_broad(node: ast.expr | None) -> bool:
    """A bare except, ``Exception`` or ``BaseException``, alone or inside a tuple."""
    if node is None:
        return True
    if isinstance(node, ast.Tuple):
        return any(_is_broad(element) for element in node.elts)
    return getattr(node, "id", getattr(node, "attr", None)) in _BROAD


def _silent(handler: ast.ExceptHandler) -> bool:
    """A broad handler whose body does nothing: no call, no raise, no value."""
    return _is_broad(handler.type) and all(
        isinstance(node, (ast.Pass, ast.Continue))
        or (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant))
        for node in handler.body
    )


def _suppresses_broadly(node: ast.AST) -> bool:
    """``contextlib.suppress`` of a broad class, which says nothing whatever the block raises."""
    if not isinstance(node, ast.Call) or getattr(node.func, "id", getattr(node.func, "attr", None)) != "suppress":
        return False
    return any(_is_broad(argument) for argument in node.args)


def silent_handlers(source: str) -> list[int]:
    return sorted(
        node.lineno
        for node in ast.walk(parse(source))
        if (isinstance(node, ast.ExceptHandler) and _silent(node)) or _suppresses_broadly(node)
    )


def test_no_broad_handler_in_plugin_code_swallows_silently() -> None:
    root = repo_root()
    files = [name for name in tracked_paths(root, *_ROOTS) if name.endswith(".py")]

    assert len(files) >= _MIN_FILES, f"read {len(files)} files, below the floor of {_MIN_FILES}"
    assert any(name.startswith("plugins/") for name in files), "no plugin source found, so nothing was checked"
    found = [f"{name}:{line}" for name in files for line in silent_handlers((root / Path(name)).read_text("utf-8"))]
    assert found == []


def test_the_detector_sees_the_swallow_it_exists_for() -> None:
    assert silent_handlers("try:\n    f()\nexcept Exception:\n    pass\n") == [3]
    assert silent_handlers("try:\n    f()\nexcept:\n    ...\n") == [3]
    assert silent_handlers("try:\n    f()\nexcept (Exception,):\n    pass\n") == [3]
    assert silent_handlers("with contextlib.suppress(Exception):\n    f()\n") == [1]
    assert silent_handlers("with suppress(OSError, BaseException):\n    f()\n") == [1]
    assert silent_handlers("with suppress(FileNotFoundError):\n    f()\n") == []
    assert silent_handlers("try:\n    f()\nexcept Exception as exc:\n    report(exc)\n") == []
