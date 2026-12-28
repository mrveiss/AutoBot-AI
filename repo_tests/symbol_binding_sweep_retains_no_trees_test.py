# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The cross-module symbol sweep and the bare-interpreter sweep hold no whole-tree set (#23021).

Each used to keep every parsed AST of thousands of files, which pushed one pytest
worker past its memory budget. These pins fail if a tree store comes back.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

from repo_tests import cross_module_symbol_binding as xmod
from repo_tests import subprocess_interpreter_is_not_a_gamble_13842_test as spawn_guard


def test_parsing_a_path_stores_no_tree_at_module_level(tmp_path: Path) -> None:
    source = tmp_path / "mod.py"
    source.write_text("x = 1\n", encoding="utf-8")
    assert isinstance(xmod.parse(source), ast.Module)
    held = [v for v in vars(xmod).values() if isinstance(v, dict) and any(isinstance(t, ast.AST) for t in v.values())]
    assert not held


def test_a_syntax_error_parses_to_none(tmp_path: Path) -> None:
    source = tmp_path / "bad.py"
    source.write_text("def (:\n", encoding="utf-8")
    assert xmod.parse(source) is None


def test_the_bare_interpreter_sweep_streams_its_trees() -> None:
    assert inspect.isgeneratorfunction(spawn_guard._parsed_production_modules)
