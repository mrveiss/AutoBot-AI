# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Every SLM reference to a node enum member names a member that exists.

``api/nodes.py`` re-enroll used ``EventType.STATUS_CHANGED`` (now ``NodeEventType``, #17312); the member is
``STATE_CHANGE``. Python resolves enum attributes only when the line runs, so
the route raised ``AttributeError`` after deleting the node's credentials and
before its commit: every re-enroll of a decommissioned node was a 500, since
#2681 shipped it, and nothing failed until a user pressed the button.

The members are read by AST from the file that defines each enum, so this guard needs
neither the ORM nor the SLM's stubbed test packages. ``Severity`` is the shared enum
the SLM records its events with (#18098).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from repo_tests._paths import repo_root
from repo_tests._reach import declare

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_ROOTS = ("autobot-slm-backend",)
#: The enums referenced by member across the SLM, by the file that defines each.
_ENUM_HOMES = {
    "NodeEventType": "autobot-slm-backend/models/database.py",
    "Severity": "autobot_shared/status_enums.py",
}


def _is_source(rel: str) -> bool:
    return (
        rel.endswith(".py")
        and "/tests/" not in rel
        and not is_test_filename(rel, include_js=False, include_conftest=False)
    )


def _source_population(root: Path) -> list[str]:
    try:
        return [rel for rel in tracked_paths(root, *_ROOTS) if _is_source(rel)]
    except EmptyEnumeration:
        return []


def _all_python(root: Path) -> int:
    try:
        return sum(1 for rel in tracked_paths(root, *_ROOTS) if rel.endswith(".py"))
    except EmptyEnumeration:
        return 0


#: Measured 2026-10-17: 562 tracked SLM .py files, roughly half non-test source.
REACH = declare(
    "slm-node-enum-members-exist",
    discover=_source_population,
    reference=_all_python,
    min_fraction=0.35,
    what="non-test SLM python source",
    roots=_ROOTS,
)


def enum_members(source: str) -> dict[str, set[str]]:
    """``{enum: {member names}}`` for the checked enums defined in *source*."""
    found: dict[str, set[str]] = {}
    for node in parse_cache.parse(source).body:
        if isinstance(node, ast.ClassDef) and node.name in _ENUM_HOMES:
            found[node.name] = {
                t.id for b in node.body if isinstance(b, ast.Assign) for t in b.targets if isinstance(t, ast.Name)
            }
    return found


def unknown_members(source: str, members: dict[str, set[str]]) -> list[tuple[int, str]]:
    """``(line, "Enum.MEMBER")`` for every reference to a member the enum lacks."""
    bad = []
    for enum, names in members.items():
        for match in re.finditer(rf"\b{enum}\.([A-Z][A-Z0-9_]*)\b", source):
            if match.group(1) not in names:
                bad.append((source.count("\n", 0, match.start()) + 1, f"{enum}.{match.group(1)}"))
    return bad


def imports_node_enums(source: str) -> bool:
    """True for every import form that can reach the enums, qualified ``import models.database`` included."""
    module = r"(models(\.database)?|autobot_shared\.status_enums)"
    shared_name = r"from autobot_shared import .*\bstatus_enums\b"
    return bool(re.search(rf"^\s*(from {module} import|import {module}\b|{shared_name})", source, re.M))


def _members() -> dict[str, set[str]]:
    members: dict[str, set[str]] = {}
    for enum, home in _ENUM_HOMES.items():
        members[enum] = enum_members((repo_root() / home).read_text(encoding="utf-8")).get(enum, set())
    return members


def test_the_node_enums_are_found():
    members = _members()
    assert "STATE_CHANGE" in members["NodeEventType"]
    assert {"WARNING", "CRITICAL"} <= members["Severity"]


def test_every_referenced_node_enum_member_exists():
    root, members, bad = repo_root(), _members(), []
    examined = REACH.examined(root)
    for rel in examined:
        source = (root / rel).read_text(encoding="utf-8")
        if imports_node_enums(source):
            bad += [f"{rel}:{line} {ref}" for line, ref in unknown_members(source, members)]
    REACH.completed(len(examined), root)
    assert not bad, f"references to node enum members that do not exist: {bad}"


def test_every_import_form_is_recognised_and_an_unrelated_one_is_not():
    for form in (
        "from models.database import NodeEventType",
        "from models import NodeEventType",
        "import models.database",
        "import models.database as db",
        "import models",
        "from autobot_shared.status_enums import Severity",
        "import autobot_shared.status_enums as enums",
        "from autobot_shared import status_enums",
    ):
        assert imports_node_enums(f"{form}\n"), form
    assert not imports_node_enums("from my_models.database import NodeEventType\nimport modelsx\n")
    assert not imports_node_enums("from autobot_shared.status_enums_x import Severity\n")
    members = {"NodeEventType": {"STATE_CHANGE"}}
    qualified = "import models.database\nx = models.database.NodeEventType.GONE\n"
    assert unknown_members(qualified, members) == [(2, "NodeEventType.GONE")]


def test_a_planted_missing_member_is_caught():
    members = {"NodeEventType": {"STATE_CHANGE"}}
    assert unknown_members("x = NodeEventType.STATUS_CHANGED\n", members) == [(1, "NodeEventType.STATUS_CHANGED")]
    assert unknown_members("x = NodeEventType.STATE_CHANGE\n", members) == []


def test_a_planted_missing_severity_is_caught():
    source = "x = Severity.WARN\ny = Severity.WARNING\nz = PortConflictSeverity.OTHER\n"
    assert unknown_members(source, {"Severity": _members()["Severity"]}) == [(1, "Severity.WARN")]
