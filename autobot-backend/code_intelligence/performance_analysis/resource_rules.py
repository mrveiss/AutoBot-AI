# Copyright 2025-2027 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Rules about resources and repeated work: unclosed handles, repeated calls, list lookups."""

import ast
from typing import Dict, Iterator, List, Set, Tuple

from code_intelligence.shared.ast_names import get_call_name
from code_intelligence.shared.scope_walk import walk_own_scope

from .rule_context import RuleContext
from .types import PerformanceIssue, PerformanceIssueType, PerformanceSeverity

_ACQUIRE_CALLS: Dict[str, Tuple[str, str]] = {
    "open": ("open()", "f.close() or a 'with' block"),
    "subprocess.Popen": ("subprocess.Popen()", "proc.wait()/.communicate() or a 'with' block"),
    **{
        f"{driver}.connect": ("database connect()", "conn.close() or a 'with' block")
        for driver in ("sqlite3", "psycopg2", "pymysql")
    },
}
_RELEASE_METHODS = frozenset({"close", "wait", "communicate"})
_EXPENSIVE_WORDS = frozenset(
    "query fetch request load loads read parse compile serialize deserialize encode decode hash encrypt decrypt".split()
)


def _kept_value(node: ast.AST) -> ast.expr | None:
    """What *node* closes, scopes, returns or stores on an object."""
    if isinstance(node, ast.withitem):
        return node.context_expr
    if isinstance(node, (ast.Return, ast.Yield)):
        return node.value
    if isinstance(node, ast.Assign) and any(isinstance(target, ast.Attribute) for target in node.targets):
        return node.value
    if isinstance(node, ast.Attribute) and node.attr in _RELEASE_METHODS:
        return node.value
    return None


def _released_or_handed_on(nodes: List[ast.AST]) -> Tuple[Set[int], Set[str]]:
    """Calls scoped by ``with``/``return``/an attribute, and names closed or handed on."""
    calls: Set[int] = set()
    names: Set[str] = set()
    for node in nodes:
        if isinstance(node, ast.withitem):
            # ``with closing(connect())`` scopes the inner call as much as the outer one.
            calls.update(id(child) for child in ast.walk(node.context_expr) if isinstance(child, ast.Call))
        value = _kept_value(node)
        for item in value.elts if isinstance(value, ast.Tuple) else [value]:
            if isinstance(item, ast.Call):
                calls.add(id(item))
            elif isinstance(item, ast.Name):
                names.add(item.id)
    return calls, names


def _unclosed_issue(ctx: RuleContext, call: ast.Call, name: str) -> PerformanceIssue:
    description, fix = _ACQUIRE_CALLS[name]
    return ctx.issue(
        call,
        PerformanceIssueType.MEMORY_LEAK_RISK,
        PerformanceSeverity.MEDIUM,
        f"{description} not scoped by a context manager or explicitly released",
        f"Use {fix} to guarantee release on all code paths",
        "Unbounded resource growth",
        "File descriptor / connection exhaustion under load",
        0.55,
        potential_false_positive=True,
        false_positive_reason="The handle may be released by code this function hands it to",
    )


def find_unclosed_resources(ctx: RuleContext, scope: ast.AST) -> Iterator[PerformanceIssue]:
    """Acquiring calls whose handle this function neither closes nor passes back."""
    nodes = list(walk_own_scope(scope))
    calls, names = _released_or_handed_on(nodes)
    owners = {
        id(node.value): node.targets[0].id
        for node in nodes
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
    }
    for node in nodes:
        if not isinstance(node, ast.Call) or get_call_name(node) not in _ACQUIRE_CALLS:
            continue
        if id(node) not in calls and owners.get(id(node)) not in names:
            yield _unclosed_issue(ctx, node, get_call_name(node))


def _is_computation(call: ast.Call, name: str) -> bool:
    """A call with arguments whose own name has an expensive verb as a whole word."""
    method = name.rsplit(".", 1)[-1]
    if not (call.args or call.keywords) or method[:1].isupper() or name == "asyncio.to_thread":
        return False
    if name.startswith("argparse.") or method == "get":
        return False
    return bool(set(method.lower().split("_")) & _EXPENSIVE_WORDS)


def find_repeated_computations(ctx: RuleContext, function: ast.AST) -> Iterator[PerformanceIssue]:
    """The same call with the same arguments written three times in one function."""
    same: Dict[str, List[ast.Call]] = {}
    for node in walk_own_scope(function):
        name = get_call_name(node) if isinstance(node, ast.Call) else None
        if name and _is_computation(node, name):
            same.setdefault(ast.dump(node), []).append(node)
    for calls in same.values():
        if len(calls) < 3:
            continue
        yield ctx.issue(
            function,
            PerformanceIssueType.REPEATED_COMPUTATION,
            PerformanceSeverity.LOW,
            f"'{get_call_name(calls[0])}' called {len(calls)} times with the same arguments",
            "Cache the result if the computation is deterministic",
            "O(1) with caching",
            "Reduced redundant computation",
            0.6,
        )


def find_list_lookups(ctx: RuleContext, tree: ast.AST) -> Iterator[PerformanceIssue]:
    """``if x in [...]`` where a set literal would do."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.If):
            continue
        for test in ast.walk(node.test):
            if not isinstance(test, ast.Compare):
                continue
            pairs = zip(test.ops, test.comparators)
            if not any(isinstance(op, (ast.In, ast.NotIn)) and isinstance(right, ast.List) for op, right in pairs):
                continue
            yield ctx.issue(
                test,
                PerformanceIssueType.LIST_FOR_LOOKUP,
                PerformanceSeverity.LOW,
                "List literal used for membership check",
                "Use set literal for O(1) lookup: if x in {...}",
                "O(n) → O(1)",
                "Faster membership checks",
                0.9,
            )
