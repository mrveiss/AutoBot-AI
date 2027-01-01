# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The web app's list of approval types that run something is the backend's (#23882).

The pages hold Approve back until the details were opened for a type that runs something on
approval. A type added on the backend and not there would be approved unread.
"""

import ast
import re

from repo_tests._paths import repo_root

from tools.lint._parse_cache import parse

_ROOT = repo_root()
_BACKEND = _ROOT / "autobot-backend"
_PAGES = _ROOT / "autobot-frontend" / "src" / "utils" / "approvalVersion.ts"


def _tree(relative: str) -> ast.Module:
    path = _BACKEND / relative
    return parse(path.read_text(encoding="utf-8"), str(path))


def _value_of(tree: ast.Module, name: str) -> ast.expr:
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else [getattr(node, "target", None)]
        if any(isinstance(t, ast.Name) and t.id == name for t in targets):
            return node.value
    raise AssertionError(f"{name} is no longer assigned at module level")


def _enum_values() -> dict[str, str]:
    enum = next(n for n in _tree("models/approval.py").body if isinstance(n, ast.ClassDef) and n.name == "ApprovalType")
    return {n.targets[0].id: n.value.value for n in enum.body if isinstance(n, ast.Assign)}


def _members(nodes: list) -> set[str]:
    """The strings behind a list of ``ApprovalType.X.value`` expressions."""
    values = _enum_values()
    return {values[node.value.attr] for node in nodes}


def _page_list(name: str) -> set[str]:
    found = re.search(rf"export const {name}[^=]*=\s*\[([^\]]*)\]", _PAGES.read_text(encoding="utf-8"))
    assert found, f"{name} is no longer a list literal in {_PAGES.name}"
    return set(re.findall(r"'([a-z_]+)'", found.group(1)))


def test_types_that_run_on_approval_match() -> None:
    hooks = _value_of(_tree("llc/services/approval_hooks.py"), "_ON_APPROVED")
    assert _page_list("TYPES_RUN_ON_APPROVAL") == _members(hooks.keys)


def test_destructive_types_match() -> None:
    declared = _value_of(_tree("models/approval.py"), "DESTRUCTIVE_APPROVAL_TYPES")
    assert _page_list("DESTRUCTIVE_APPROVAL_TYPES") == _members(declared.elts)
