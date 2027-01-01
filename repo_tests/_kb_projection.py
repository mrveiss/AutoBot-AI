# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What counts as a write to the ``app.state.knowledge_base`` projection (#18122, #18147).

Matched forms: assignment to ``<x>.state.knowledge_base``, to ``.knowledge_base`` on a name
bound to ``<x>.state``, to ``<x>.__dict__["knowledge_base"]``, any of those inside a tuple
or list target, and ``setattr(<x>, "knowledge_base", ...)``.
"""

from __future__ import annotations

import ast
from typing import Iterator

_ATTR = "knowledge_base"
#: Every matched form spells the name, so a file without it cannot write the projection.
PREFILTER = _ATTR


def state_aliases(tree: ast.AST) -> set[str]:
    """Names bound anywhere in *tree* to some ``<x>.state``."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)):
            targets, value = [node.target], node.value
        else:
            continue
        if isinstance(value, ast.Attribute) and value.attr == "state":
            names |= {t.id for t in targets if isinstance(t, ast.Name)}
    return names


def _flatten(target: ast.expr) -> Iterator[ast.expr]:
    if isinstance(target, (ast.Tuple, ast.List)):
        for element in target.elts:
            yield from _flatten(element)
    elif isinstance(target, ast.Starred):
        yield from _flatten(target.value)
    else:
        yield target


def _is_name_literal(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and node.value == _ATTR


def _is_projection_target(target: ast.expr, aliases: set[str]) -> bool:
    if isinstance(target, ast.Subscript):
        holder = target.value
        return isinstance(holder, ast.Attribute) and holder.attr == "__dict__" and _is_name_literal(target.slice)
    if not isinstance(target, ast.Attribute) or target.attr != _ATTR:
        return False
    if isinstance(target.value, ast.Name) and target.value.id in aliases:
        return True
    return ast.unparse(target).endswith(".state." + _ATTR)


def writes_projection(node: ast.AST, aliases: set[str]) -> bool:
    """True when *node* writes the projection; *aliases* comes from :func:`state_aliases`."""
    if isinstance(node, ast.Call):
        is_setattr = isinstance(node.func, ast.Name) and node.func.id == "setattr"
        return is_setattr and len(node.args) > 1 and _is_name_literal(node.args[1])
    if isinstance(node, ast.Assign):
        targets = node.targets
    elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
        targets = [node.target]
    else:
        return False
    return any(_is_projection_target(t, aliases) for target in targets for t in _flatten(target))
