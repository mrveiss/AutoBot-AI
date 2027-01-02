# Copyright 2025-2027 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Rules about async functions: calls that block the event loop, awaits that could run together."""

import ast
from typing import Dict, Iterator, List, Set, Tuple

from code_intelligence.shared.ast_names import get_call_name
from code_intelligence.shared.scope_walk import NodeContext, Run, dotted_name, independent_runs, read_names

from .patterns import BLOCKING_IO_PATTERNS_HIGH_CONFIDENCE
from .rule_context import RuleContext
from .types import PerformanceIssue, PerformanceIssueType, PerformanceSeverity

_CURSOR_NAMES = frozenset({"cursor", "cur"})
_CURSOR_METHODS = frozenset({"execute", "executemany", "fetchone", "fetchall", "fetchmany"})
# Arguments that stand for one connection, which two concurrent calls must not share.
_SHARED_HANDLES = frozenset({"db", "session", "conn", "connection", "cursor", "pipe", "pipeline"})


def _blocking_match(name: str) -> Tuple[str, float] | None:
    """``(recommendation, confidence)`` when *name* is a call that blocks."""
    if name in BLOCKING_IO_PATTERNS_HIGH_CONFIDENCE:
        recommendation, confidence, _ = BLOCKING_IO_PATTERNS_HIGH_CONFIDENCE[name]
        return recommendation, confidence
    if name in {"open", "io.open"}:
        recommendation, confidence, _ = BLOCKING_IO_PATTERNS_HIGH_CONFIDENCE["builtins.open"]
        return recommendation, confidence
    parts = name.split(".")
    if len(parts) >= 2 and parts[-2] in _CURSOR_NAMES and parts[-1] in _CURSOR_METHODS:
        return "Use an async database driver", 0.6
    return None


def _import_aliases(contexts: List[NodeContext]) -> Dict[str, str]:
    """``local name -> imported name`` for ``import x as y`` and ``from x import y``."""
    aliases: Dict[str, str] = {}
    for each in contexts:
        node = each.node
        if isinstance(node, ast.Import):
            aliases.update({alias.asname: alias.name for alias in node.names if alias.asname})
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            aliases.update({alias.asname or alias.name: f"{node.module}.{alias.name}" for alias in node.names})
    return aliases


def _imported_name(name: str, aliases: Dict[str, str]) -> str:
    head, dot, rest = name.partition(".")
    return aliases.get(head, head) + dot + rest


def _sleep_issue(ctx: RuleContext, call: ast.Call) -> PerformanceIssue:
    return ctx.issue(
        call,
        PerformanceIssueType.SYNC_IN_ASYNC,
        PerformanceSeverity.CRITICAL,
        "time.sleep() blocks the event loop in async context",
        "Use await asyncio.sleep() instead",
        "Blocks event loop",
        "Halts all async operations",
        0.95,
        optimized_code="await asyncio.sleep(seconds)",
    )


def _blocking_issue(ctx: RuleContext, call: ast.Call, name: str, match: Tuple[str, float]) -> PerformanceIssue:
    recommendation, confidence = match
    if confidence >= 0.9:
        severity = PerformanceSeverity.HIGH
    else:
        severity = PerformanceSeverity.MEDIUM if confidence >= 0.8 else PerformanceSeverity.LOW
    return ctx.issue(
        call,
        PerformanceIssueType.BLOCKING_IO_IN_ASYNC,
        severity,
        f"Blocking operation '{name}' in async function",
        recommendation,
        "Blocks event loop",
        "Degrades async performance",
        confidence,
    )


def find_calls_blocking_the_loop(ctx: RuleContext, contexts: List[NodeContext]) -> Iterator[PerformanceIssue]:
    """Un-awaited blocking calls made by an async function itself, not by a function nested in it."""
    awaited: Set[int] = {id(each.node.value) for each in contexts if isinstance(each.node, ast.Await)}
    aliases = _import_aliases(contexts)
    for each in contexts:
        call = each.node
        if not isinstance(each.function, ast.AsyncFunctionDef) or not isinstance(call, ast.Call) or id(call) in awaited:
            continue
        name = dotted_name(call.func)  # ``Path(p).open`` has none and is not the builtin
        name = _imported_name(name, aliases) if name else None
        match = _blocking_match(name) if name else None
        if name == "time.sleep":
            yield _sleep_issue(ctx, call)
        elif match:
            yield _blocking_issue(ctx, call, name, match)


def _awaited_call(statement: ast.stmt) -> ast.Call | None:
    """The call of ``await f()`` or ``x = await f()``."""
    if isinstance(statement, ast.Assign):
        if not all(isinstance(target, (ast.Name, ast.Tuple)) for target in statement.targets):
            return None
    elif not isinstance(statement, ast.Expr):
        return None
    value = statement.value
    if not isinstance(value, ast.Await) or not isinstance(value.value, ast.Call):
        return None
    return None if get_call_name(value.value) in {"asyncio.sleep", "asyncio.gather"} else value.value


def _share_a_resource(earlier: ast.Call, later: ast.Call) -> bool:
    """Same receiver (one object, one connection) or the same connection handed to both."""
    receivers = [(get_call_name(call) or "").rpartition(".")[0] for call in (earlier, later)]
    if receivers[0] and receivers[0] == receivers[1]:
        return True
    return bool(read_names(earlier) & read_names(later) & _SHARED_HANDLES)


def _sequential_issue(ctx: RuleContext, run: Run) -> PerformanceIssue:
    first, last = run[0][0], run[-1][0]
    span = ast.Pass(lineno=first.lineno, end_lineno=last.end_lineno)
    return ctx.issue(
        span,
        PerformanceIssueType.SEQUENTIAL_AWAITS,
        PerformanceSeverity.MEDIUM,
        f"{len(run)} sequential awaits could run in parallel",
        "Use asyncio.gather() for independent async operations",
        "O(n) → O(1) latency",
        "Significant latency reduction",
        0.6,
        optimized_code="results = await asyncio.gather(coro1(), coro2(), coro3())",
        metrics={"await_count": len(run)},
    )


def find_sequential_awaits(ctx: RuleContext, tree: ast.AST) -> Iterator[PerformanceIssue]:
    """Three or more neighbouring awaits that use nothing of each other."""
    for run in independent_runs(tree, _awaited_call, 3, _share_a_resource):
        yield _sequential_issue(ctx, run)
