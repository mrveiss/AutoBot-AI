# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every literal type that reaches the memory graph is in its vocabulary (#13840).

A literal counts when the call it belongs to is a graph call. ``entity_type=`` is also a
keyword of other stores (audit rows, config revisions, shares); those calls have other names.
Types built at run time are not literals and are not seen here.
"""

import ast
from pathlib import Path
from typing import Iterator

from autobot_memory_graph.core import ENTITY_TYPES, RELATION_TYPES, canonical_relation_type
from services.security_memory_integration import SECURITY_TO_BASE_RELATION
from tools.lint._parse_cache import parse
from tools.lint._scan_helpers import TRACKED_PY_FLOOR, tracked_paths

REPO_ROOT = Path(__file__).resolve().parents[1]

#: call name -> positional index of the type argument (None: keyword only)
ENTITY_CALLS = {
    "create_entity": 0,
    "get_or_create_entity": 0,
    "_create_platform_entity": None,
    "search_entities": None,
    "_search_all_owners": None,
    "get_entities_as_of": 0,
    "EntityCandidate": None,
}
RELATION_CALLS = {"create_relation": 2, "create_relation_by_id": 2, "delete_relation": 2, "RelationCandidate": None}
#: Takes the security names and maps them before they reach the graph.
SECURITY_RELATION_CALLS = {"_create_security_relation": 2}


def _call_name(call: ast.Call) -> str:
    func = call.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


def _literals(calls: dict, keyword: str) -> Iterator[tuple[str, str]]:
    """``(where, value)`` for each literal type passed to one of ``calls`` in product code."""
    paths = tracked_paths(REPO_ROOT, "*.py")
    assert len(paths) >= TRACKED_PY_FLOOR
    for rel in paths:
        if rel.endswith("_test.py") or "/tests/" in rel or Path(rel).name.startswith("test_"):
            continue
        source = (REPO_ROOT / rel).read_text(encoding="utf-8", errors="replace")
        if not any(name in source for name in calls):
            continue
        for node in ast.walk(parse(source, filename=rel)):
            if not isinstance(node, ast.Call) or _call_name(node) not in calls:
                continue
            value = next((k.value for k in node.keywords if k.arg == keyword), None)
            index = calls[_call_name(node)]
            if value is None and index is not None and len(node.args) > index:
                value = node.args[index]
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                yield f"{rel}:{node.lineno}", value.value


def test_every_entity_type_literal_is_canonical():
    found = list(_literals(ENTITY_CALLS, "entity_type"))

    assert len(found) >= 9, f"the walk lost sites: {found}"
    assert [hit for hit in found if hit[1] not in ENTITY_TYPES] == []


def test_every_relation_type_literal_is_canonical():
    found = list(_literals(RELATION_CALLS, "relation_type"))

    assert len(found) >= 11, f"the walk lost sites: {found}"
    assert [hit for hit in found if canonical_relation_type(hit[1]) not in RELATION_TYPES] == []


def test_every_security_relation_literal_has_a_mapping():
    found = list(_literals(SECURITY_RELATION_CALLS, "relation_type"))

    assert len(found) >= 4, f"the walk lost sites: {found}"
    assert [hit for hit in found if hit[1] not in SECURITY_TO_BASE_RELATION] == []
