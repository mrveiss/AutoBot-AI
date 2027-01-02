# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The places that keep their own "a person must say yes" state are listed, and only leave (#13421).

The one record of an approval is the ``approvals`` table. ``ROOMS`` names the files that still keep
waiting state of their own; a pull request that moves one into the table removes its line.

WHAT IS SEEN, in product ``.py`` under ``_ROOTS`` (tests excluded), by four shapes:

* a name like ``pending_approvals`` / ``..._approval_events`` bound to an empty container
  (``field(default_factory=dict)`` included),
* a string that is a Redis key or channel holding ``approval:pending`` and its spellings, or a
  ``checkpoint:...:decision`` key,
* a call to LangGraph's ``interrupt``,
* a use of ``EventType.APPROVAL_RESPONSE``.

WHAT IS NOT SEEN: a "pending" that is computed and stored nowhere (a plugin's required minus
granted capabilities, ``plugin_manager.py``), a key or name in other words, a key assembled from
parts, and any non-Python source. Nor is a private table of waiting requests written with
``session.add``, or a second wait added to a file already listed: the check is per file. A clean
run says nothing about those.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._ratchet_base import keys_added_over_base
from repo_tests._reach import declare

from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_ROOTS = ("autobot-backend", "autobot-slm-backend", "autobot_shared")
_TEST = re.compile(r"(^|/)(tests?/|testkit/|test_[^/]*\.py$|[^/]*_test\.py$|conftest\.py$)")
_NAME = re.compile(r"(?i)(pending_?approvals?|approval_?(events|futures|waiters))$")
_KEY = re.compile(r"(?i)(approvals?:pending|:pending_approval|checkpoint:[^ ]*:decision)")

#: The waiting rooms. A key the base does not have fails (``test_no_room_is_added_to_the_list``).
ROOMS: dict[str, str] = {
    "autobot-backend/agent_loop/loop.py": "agent loop tool approval, on the event stream",
    "autobot-backend/api/workflow.py": "orchestrated workflow step, in process memory",
    "autobot-backend/chat_workflow/graph.py": "agent tool in chat, graph checkpoint",
    "autobot-backend/security_layer.py": "security-layer command, in process memory",
    "autobot-backend/services/autoresearch/auto_research_agent.py": "research checkpoint, Redis; goes on unanswered",
    "autobot-backend/services/command_execution_queue.py": "terminal command, Redis",
    "autobot-backend/services/knowledge/autonomous_loop.py": "search tuning variant, memory and Redis",
    "autobot-backend/services/workflow_automation/executor.py": "workflow plan, in process memory",
}
#: Matched by a shape above, and not a place that waits for an approval.
NOT_ROOMS: dict[str, str] = {
    "autobot-backend/chat_workflow/stall_escalation.py": "asks how to continue a stalled turn, not for permission",
    "autobot-backend/events/types.py": "builds the event; nothing waits there",
}


def _modules(root: Path) -> list[Path]:
    try:
        tracked = tracked_paths(root, *_ROOTS)
    except EmptyEnumeration:
        return []
    return [root / rel for rel in tracked if rel.endswith(".py") and not _TEST.search(rel)]


REACH = declare(
    "approval-waiting-rooms",
    discover=_modules,
    floor=4300,
    growth=300,  # ordinary growth between repins must not turn an unrelated PR red
    what="non-test Python modules",
    roots=_ROOTS,
)


def _is_empty_container(value: ast.expr | None) -> bool:
    if isinstance(value, ast.Dict):
        return not value.keys
    if isinstance(value, (ast.List, ast.Set)):
        return not value.elts
    if not isinstance(value, ast.Call) or value.args or value.keywords:
        return False  # ``dict(pending)`` copies something; it is not a new store
    return getattr(value.func, "id", "") in {"dict", "set", "list"}


def _is_empty_field(value: ast.expr | None) -> bool:
    """``field(default_factory=dict)``: a dataclass's empty container."""
    return (
        isinstance(value, ast.Call)
        and getattr(value.func, "id", "") == "field"
        and any(
            k.arg == "default_factory" and getattr(k.value, "id", "") in {"dict", "set", "list"} for k in value.keywords
        )
    )


def _binds_a_waiting_store(node: ast.AST) -> bool:
    if not isinstance(node, (ast.Assign, ast.AnnAssign)):
        return False
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    names = (getattr(t, "attr", None) or getattr(t, "id", "") for t in targets)
    empty = _is_empty_container(node.value) or _is_empty_field(node.value)
    return empty and any(_NAME.search(name) for name in names)


def _imports_interrupt(tree: ast.AST) -> bool:
    return any(
        isinstance(n, ast.ImportFrom) and n.module == "langgraph.types" and "interrupt" in {a.name for a in n.names}
        for n in ast.walk(tree)
    )


def keeps_waiting_state(source: str, rel: str = "x.py") -> bool:
    """Whether *source* has one of the four shapes in the module docstring."""
    tree = parse_cache.parse(source, rel)
    interrupts = _imports_interrupt(tree)
    for node in ast.walk(tree):
        if _binds_a_waiting_store(node):
            return True
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if " " not in node.value and _KEY.search(node.value):
                return True
        if interrupts and isinstance(node, ast.Call) and getattr(node.func, "id", "") == "interrupt":
            return True
        if isinstance(node, ast.Attribute) and node.attr == "APPROVAL_RESPONSE":
            return True
    return False


def _found(root: Path) -> set[str]:
    files = REACH.examined(root)
    hits = {
        p.relative_to(root).as_posix()
        for p in files
        if keeps_waiting_state(p.read_text(encoding="utf-8"), p.relative_to(root).as_posix())
    }
    REACH.completed(files)
    return hits


def test_the_lists_are_exactly_the_tree() -> None:
    listed = set(ROOMS) | set(NOT_ROOMS)
    found = _found(repo_root())
    assert not found - listed, (
        f"new waiting state outside the `approvals` table: {sorted(found - listed)}. "
        "File an approval row instead (services/approval_gate_service.py, #13421)."
    )
    assert not listed - found, f"listed but no longer matched, remove from the list: {sorted(listed - found)}"


def test_no_room_is_added_to_the_list() -> None:
    added = keys_added_over_base(repo_root(), "repo_tests/approval_waiting_rooms_13421_test.py", "ROOMS", ROOMS)
    assert not added, f"ROOMS only gets shorter: file an approval row instead of listing {added} (#13421)"


@pytest.mark.parametrize(
    "source",
    [
        "self.pending_approvals: dict = {}",
        "pending_approvals: dict = field(default_factory=dict)",
        'KEY = "autoresearch:checkpoint:{session_id}:{cp_type}:decision"',
        "self._plan_approval_events = dict()",
        'KEY = "autoresearch:approval:pending:{session_id}"',
        'CHANNEL = "skills:approvals:pending"',
        "from langgraph.types import interrupt\nd = interrupt(card)",
        "x = EventType.APPROVAL_RESPONSE",
    ],
)
def test_each_shape_is_seen(source: str) -> None:
    assert keeps_waiting_state(source)


@pytest.mark.parametrize(
    "source",
    [
        "pending_approvals = security_layer.get_pending_approvals()",
        'MESSAGE = "no approval:pending key here"',
        "await interrupt(pty)",
        "rows = []",
        "pending_approval = dict(pending)",
    ],
)
def test_a_reader_is_not_a_room(source: str) -> None:
    assert not keeps_waiting_state(source)
