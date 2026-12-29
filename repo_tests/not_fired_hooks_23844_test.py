# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The list of hooks nothing fires matches the ``call_hook`` call sites (#23844)."""

from __future__ import annotations

import ast
from pathlib import Path

from repo_tests._paths import repo_root

from autobot_shared.plugin_sdk.hooks import HOOK_REGISTRY, Hook
from autobot_shared.plugin_sdk.point_catalog import NOT_FIRED_HOOKS
from autobot_shared.testfile_names import is_test_filename
from tools.lint._parse_cache import parse
from tools.lint._scan_helpers import tracked_paths

#: 11 call sites when this was written; far fewer means the scan lost a root.
_MIN_SITES = 6


def _hook_name(node: ast.expr) -> str | None:
    """The hook a first argument names: a string, ``Hook.X`` or ``Hook.X.value``; None when it cannot be read."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Attribute) and node.attr == "value":
        node = node.value
    if isinstance(node, ast.Attribute) and getattr(node.value, "id", None) == "Hook":
        return Hook[node.attr].value
    return None


def _fired(root: Path) -> list[str | None]:
    names = []
    for name in tracked_paths(root, "autobot-backend", "autobot_shared", "plugins"):
        rel = Path(name)
        if rel.suffix != ".py" or is_test_filename(rel.name) or "tests" in rel.parts:
            continue
        for node in ast.walk(parse((root / rel).read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "call_hook" and node.args:
                names.append(_hook_name(node.args[0]))
    return names


def test_the_not_fired_list_is_every_hook_without_a_call_site() -> None:
    fired = _fired(repo_root())

    assert len(fired) >= _MIN_SITES, f"read {len(fired)} call_hook sites, below the floor of {_MIN_SITES}"
    assert None not in fired, "a call_hook names its hook in a way this check cannot read"
    assert NOT_FIRED_HOOKS == set(HOOK_REGISTRY) - set(fired) - {"custom"}
