# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""AST helpers shared by the redaction vocabulary census and its sibling rules (#18169)."""

from __future__ import annotations

import ast
from typing import Set


def dunder_all_collections(tree: ast.AST) -> Set[int]:
    """Ids of the ``__all__`` list literals: export names, never key names (#18169)."""
    return {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets)
    }


def string_collection_assigned_to(tree: ast.AST, name: str) -> Set[str]:
    """The string literals of ``NAME = [..]`` / ``{..}`` / ``frozenset({..})``, read without importing the module."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            value = node.value
            if isinstance(value, ast.Call) and value.args:
                value = value.args[0]
            return {ast.literal_eval(e) for e in getattr(value, "elts", [])}
    raise LookupError(f"no collection literal assigned to {name}")
