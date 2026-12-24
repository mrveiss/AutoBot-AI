# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``config_manager.get("a.b")`` never finds a value; ``get_nested("a.b")`` does (#23767).

``ConfigManager.get()`` is a flat lookup, so a dotted key always returned the default written beside
it and the configured value was ignored. The scan flags a dotted literal, or an f-string with a dot,
passed to ``get()`` on a name bound to the config manager. A key held in a variable is not seen.

``PENDING`` holds the calls not repaired yet, each with the reason. It only shrinks.
"""

from __future__ import annotations

import ast
import re
from collections import Counter
from pathlib import Path

from repo_tests._paths import repo_root
from repo_tests._reach import declare

from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_ROOT = repo_root()
_ROOTS = ("autobot-backend",)
_TEST_PATH = re.compile(r"(^|/)(tests?|testing|fixtures)/|_test\.py$|(^|/)(test_[^/]*|conftest)\.py$")

_DECISION = "repairing it would activate a setting that has had no effect; needs an owner decision (#23767)"
PENDING: dict[str, tuple[int, str]] = {
    "autobot-backend/auth_middleware.py": (1, _DECISION),
    "autobot-backend/desktop_streaming_manager.py": (1, _DECISION),
    "autobot-backend/knowledge/base.py": (6, _DECISION),
    "autobot-backend/services/kb_wipe_chroma.py": (2, _DECISION),
    "autobot-backend/services/secrets_service.py": (1, _DECISION),
    "autobot-backend/api/llm.py": (1, "an open PR edits this file (#23769)"),
    "autobot-backend/api/llm_optimization.py": (3, "an open PR edits this file (#23769)"),
}


def _python_files(root: Path) -> list[str]:
    try:
        return [p for p in tracked_paths(root, *_ROOTS) if p.endswith(".py")]
    except EmptyEnumeration:
        return []


def _source_files(root: Path) -> list[str]:
    return [p for p in _python_files(root) if not _TEST_PATH.search(p)]


REACH = declare(
    "config-manager-dotted-get-23767",
    discover=_source_files,
    reference=lambda root: len(_python_files(root)),
    min_fraction=0.3,
    what="non-test python source",
    roots=_ROOTS,
)


def _name(node: ast.AST) -> str:
    return getattr(node, "id", getattr(node, "attr", ""))


def _manager_names(tree: ast.AST) -> tuple[set[str], set[str]]:
    """Names bound to the config manager in *tree*, and the names of the function that returns it."""
    managers, getters = {"config_manager"}, {"get_config_manager"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in ("config", "config.manager"):
            for alias in node.names:
                if alias.name == "get_config_manager":
                    getters.add(alias.asname or alias.name)
                elif alias.name == "config_manager":
                    managers.add(alias.asname or alias.name)
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            value = node.value.values[-1] if isinstance(node.value, ast.BoolOp) else node.value
            if (isinstance(value, ast.Call) and _name(value.func) in getters) or _name(value) == "config_manager":
                managers.update(_name(target) for target in node.targets)
    return managers, getters


def _dotted(key: ast.AST) -> bool:
    parts = key.values if isinstance(key, ast.JoinedStr) else [key]
    return any(isinstance(p, ast.Constant) and isinstance(p.value, str) and "." in p.value for p in parts)


def dotted_gets(source: str) -> list[int]:
    """The line of every dotted key passed to the config manager's flat ``get()``."""
    if "config_manager" not in source:
        return []
    tree = parse_cache.parse(source)
    managers, getters = _manager_names(tree)
    lines = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get"):
            continue
        owner = node.func.value
        is_manager = _name(owner.func) in getters if isinstance(owner, ast.Call) else _name(owner) in managers
        if is_manager and node.args and _dotted(node.args[0]):
            lines.append(node.lineno)
    return sorted(lines)


def test_no_dotted_key_is_passed_to_the_flat_get() -> None:
    found = {p: dotted_gets((_ROOT / p).read_text(encoding="utf-8")) for p in REACH.examined(_ROOT)}
    counts = Counter({p: len(lines) for p, lines in found.items() if lines})
    recorded = {p: count for p, (count, _why) in PENDING.items()}
    new = [f"{p}: lines {found[p]}" for p, n in sorted(counts.items()) if n > recorded.get(p, 0)]
    stale = [f"{p}: recorded {n}, now {counts[p]}" for p, n in sorted(recorded.items()) if counts[p] < n]
    assert not new, "get() does not follow dots, use get_nested():\n" + "\n".join(new)
    assert not stale, "repaired or gone -- lower or delete the entry:\n" + "\n".join(stale)


def test_every_way_of_holding_the_manager_is_seen() -> None:
    source = """
from config import config_manager
from config import config_manager as cfg
from config.manager import get_config_manager as _manager

config = _manager()


class Service:
    def __init__(self, manager=None):
        self.settings = manager or _manager()
        self.a = self.settings.get("a.b", 1)


b = config_manager.get("a.b")
c = config.get("a.b")
d = _manager().get(f"services.{b}.host")
e = cfg.get("a.b")
plain = config_manager
f = plain.get("a.b")
"""
    assert len(dotted_gets(source)) == 6


def test_a_flat_key_a_nested_read_and_another_mapping_pass() -> None:
    source = """
from config.manager import get_config_manager

config = get_config_manager()
a = config.get("backend", {})
b = config.get_nested("backend.timeout", 60)
c = {}.get("a.b")
d = headers.get("a.b")
"""
    assert dotted_gets(source) == []
