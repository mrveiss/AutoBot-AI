# Copyright 2025-2027 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Rules about what a loop repeats: nesting, database calls, HTTP calls, string building."""

import ast
from typing import Iterator, List, Set, Tuple

from autobot_shared.ast_own_scope import owned_nodes
from code_intelligence.shared.ast_names import get_call_name
from code_intelligence.shared.scope_walk import (
    FOR_LOOPS,
    NodeContext,
    bound_names,
    dotted_name,
    flowing_names,
    pipeline_names,
    read_names,
)

from .patterns import (
    DB_OBJECTS,
    DB_OPERATIONS_CONTEXTUAL,
    DB_OPERATIONS_FALSE_POSITIVES,
    DB_OPERATIONS_HIGH_CONFIDENCE,
    LEGACY_DB_OPERATIONS,
)
from .rule_context import RuleContext
from .types import COMPLEXITY_LEVELS, PerformanceIssue, PerformanceIssueType, PerformanceSeverity

_COLLECTION_CALLS = frozenset({"get_collection", "get_or_create_collection", "create_collection"})
_VECTOR_KEYWORDS = frozenset({"ids", "documents", "embeddings"})
_HTTP_PREFIXES = ("requests.", "urllib.", "httpx.", "aiohttp.", "http.client.", "urllib3.")


def _is_fixed_size(node: ast.expr) -> bool:
    """A literal, a constant-bound ``range`` or an upper-case constant: its size does not grow."""
    if isinstance(node, (ast.Constant, ast.List, ast.Tuple, ast.Set, ast.Dict)):
        return True
    if isinstance(node, ast.Name):
        return node.id.isupper()
    if isinstance(node, ast.Attribute):
        return node.attr.isupper()
    if isinstance(node, ast.Call):
        if get_call_name(node) == "range":
            return all(isinstance(arg, ast.Constant) for arg in node.args)
        return isinstance(node.func, ast.Attribute) and _is_fixed_size(node.func.value)
    return False


_SAME_ITEMS = frozenset({"enumerate", "reversed", "sorted", "list", "zip"})


def _sized_by(iterable: ast.expr) -> List[ast.expr]:
    """What the number of iterations comes from: a slice or an index range is its collection."""
    if isinstance(iterable, ast.Subscript) and isinstance(iterable.slice, ast.Slice):
        return _sized_by(iterable.value)
    if isinstance(iterable, ast.Call) and get_call_name(iterable) == "range" and iterable.args:
        stop = iterable.args[1] if len(iterable.args) > 1 else iterable.args[0]
        lengths = [n for n in ast.walk(stop) if isinstance(n, ast.Call) and get_call_name(n) == "len" and n.args]
        return [length.args[0] for length in lengths] or [stop]
    if isinstance(iterable, ast.Call) and get_call_name(iterable) in _SAME_ITEMS:
        return [size for arg in iterable.args for size in _sized_by(arg)]
    return [iterable]


def _index_names(loops: Tuple[ast.AST, ...]) -> Set[str]:
    """Position counters of the outer loops (``range`` and ``enumerate``)."""
    names: Set[str] = set()
    for loop in loops:
        call = get_call_name(loop.iter) if isinstance(loop.iter, ast.Call) else None
        if call == "range":
            names |= read_names(loop.target)
        elif call == "enumerate" and isinstance(loop.target, ast.Tuple):
            names |= read_names(loop.target.elts[0])
    return names


def _is_window(iterable: ast.expr, counters: Set[str]) -> bool:
    """A batch: ``x[i:i + n]`` or ``range(i, min(i + n, end))``, both ends moving with an outer counter."""
    ends: List[ast.expr | None] = []
    if isinstance(iterable, ast.Subscript) and isinstance(iterable.slice, ast.Slice):
        ends = [iterable.slice.lower, iterable.slice.upper]
    elif isinstance(iterable, ast.Call) and get_call_name(iterable) == "range" and len(iterable.args) > 1:
        ends = iterable.args[:2]
    elif isinstance(iterable, ast.Call) and get_call_name(iterable) in _SAME_ITEMS:
        return any(_is_window(arg, counters) for arg in iterable.args)
    return bool(ends) and all(end is not None and read_names(end) & counters for end in ends)


def _is_independent(loop: ast.AST, outer: Tuple[ast.AST, ...]) -> bool:
    """True when *loop* walks its own collection, or pairs up the one an outer loop walks."""
    if _is_fixed_size(loop.iter):
        return False
    if not outer:
        return True
    if _is_window(loop.iter, flowing_names(owned_nodes(outer[0]), _index_names(outer))):
        return False
    sizes = _sized_by(loop.iter)
    # ``range(i)`` is the lower half of all pairs, although ``i`` comes from the outer loop.
    if any(isinstance(size, ast.Name) and size.id in _index_names(outer) for size in sizes):
        return True
    seeds = set().union(*(bound_names(each) for each in outer))
    derived = flowing_names(owned_nodes(outer[0]), seeds)
    return any(not read_names(size) & derived for size in sizes)


def _nested_loop_issue(ctx: RuleContext, loop: ast.AST, level: int) -> PerformanceIssue:
    complexity = COMPLEXITY_LEVELS.get(level + 1, "O(n^4+)")
    return ctx.issue(
        loop,
        PerformanceIssueType.NESTED_LOOP_COMPLEXITY,
        PerformanceSeverity.HIGH if level >= 3 else PerformanceSeverity.MEDIUM,
        f"Nested loop depth {level} has {complexity} complexity",
        "Consider using hash-based lookups, caching, or algorithm optimization",
        complexity,
        "Significant slowdown with large inputs",
        0.8,
        metrics={"loop_depth": level},
    )


def find_nested_loops(ctx: RuleContext, contexts: List[NodeContext]) -> Iterator[PerformanceIssue]:
    """``for`` loops over collections that multiply each other's size."""
    for each in contexts:
        if not isinstance(each.node, FOR_LOOPS):
            continue
        chain = tuple(loop for loop in each.loops if isinstance(loop, FOR_LOOPS)) + (each.node,)
        independent = [_is_independent(loop, chain[:index]) for index, loop in enumerate(chain)]
        level = sum(independent)
        if independent[-1] and level >= 2:
            yield _nested_loop_issue(ctx, each.node, level)


def _database_confidence(call_name: str) -> float:
    """Confidence that *call_name* is one database round trip; 0.0 when it is not."""
    lower = call_name.lower()
    if any(lower == fp.lower() or lower.endswith("." + fp.lower()) for fp in DB_OPERATIONS_FALSE_POSITIVES):
        return 0.0
    parts = lower.split(".")
    owner, method = (parts[-2], parts[-1]) if len(parts) >= 2 else ("", lower)
    if method == "get" and owner in {"session", "collection"}:
        return 0.0
    for pattern in DB_OPERATIONS_HIGH_CONFIDENCE:
        if lower == pattern:
            return 0.95
        if lower.endswith("." + pattern.split(".")[-1]) and owner in DB_OBJECTS:
            return 0.90
    if owner in DB_OPERATIONS_CONTEXTUAL.get(method, ()):
        return 0.85
    return 0.70 if owner and method in LEGACY_DB_OPERATIONS else 0.0


def _collection_names(tree: ast.AST) -> Set[str]:
    """Names assigned from a collection call, also one handed to ``asyncio.to_thread``."""
    names: Set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Assign, ast.AnnAssign)) or node.value is None:
            continue
        if any(getattr(part, "attr", getattr(part, "id", None)) in _COLLECTION_CALLS for part in ast.walk(node.value)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names.update(filter(None, map(dotted_name, targets)))
    return names


def _call_confidence(call: ast.Call, name: str, collections: Set[str]) -> float:
    """``.add`` is a round trip only on a vector store; a set or a session just keeps the item."""
    receiver, _, method = name.rpartition(".")
    if method.lower() != "add" or not receiver:
        return _database_confidence(name)
    stores = receiver in collections or any(keyword.arg in _VECTOR_KEYWORDS for keyword in call.keywords)
    return 0.90 if stores else 0.0


def _is_batched(call: ast.Call, call_name: str, pipelines: Set[str]) -> bool:
    """A call staged on a pipeline, or one that already takes many items (``*keys``)."""
    if any(isinstance(arg, ast.Starred) for arg in call.args):
        return True
    receiver = call_name.rpartition(".")[0]
    return receiver in pipelines or "pipe" in receiver.rsplit(".", 1)[-1].lower()


def _database_issue(ctx: RuleContext, call: ast.Call, name: str, confidence: float) -> PerformanceIssue:
    return ctx.issue(
        call,
        PerformanceIssueType.N_PLUS_ONE_QUERY,
        PerformanceSeverity.HIGH if confidence >= 0.8 else PerformanceSeverity.MEDIUM,
        f"Database operation '{name}' inside loop (N+1 pattern)",
        "Batch queries or use bulk operations",
        "O(n) database calls",
        "Major database bottleneck",
        confidence,
        optimized_code="Use batch fetch: db.query(...).filter(id.in_(ids))",
        potential_false_positive=confidence < 0.7,
    )


def find_queries_in_loops(ctx: RuleContext, contexts: List[NodeContext], tree: ast.AST) -> Iterator[PerformanceIssue]:
    """The first database call of each loop body, counted for the innermost loop only."""
    pipelines = pipeline_names(tree)
    collections = _collection_names(tree)
    reported: Set[int] = set()
    for each in contexts:
        if not each.loops or not isinstance(each.node, ast.Call) or id(each.loops[-1]) in reported:
            continue
        name = get_call_name(each.node)
        if not name or _is_batched(each.node, name, pipelines):
            continue
        confidence = _call_confidence(each.node, name, collections)
        if confidence:
            reported.add(id(each.loops[-1]))
            yield _database_issue(ctx, each.node, name, confidence)


def _is_http_request(name: str) -> bool:
    lower = name.lower()
    method = name.rsplit(".", 1)[-1]
    if lower.startswith("urllib.parse.") or method[:1].isupper():
        return False
    return lower.startswith(_HTTP_PREFIXES) or lower == "fetch"


def find_requests_in_loops(ctx: RuleContext, contexts: List[NodeContext]) -> Iterator[PerformanceIssue]:
    """HTTP requests sent once per iteration."""
    for each in contexts:
        if not each.loops or not isinstance(each.node, ast.Call):
            continue
        name = get_call_name(each.node)
        if not name or not _is_http_request(name):
            continue
        yield ctx.issue(
            each.node,
            PerformanceIssueType.UNBATCHED_API_CALLS,
            PerformanceSeverity.HIGH,
            f"HTTP request '{name}' inside loop",
            "Batch API calls or use async parallel requests",
            "O(n) network round-trips",
            "Major latency bottleneck",
            0.90,
            optimized_code="Use asyncio.gather() for parallel requests",
        )


def _is_text(node: ast.expr) -> bool:
    """An expression that is visibly a string."""
    if isinstance(node, ast.JoinedStr):
        return True
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str)
    if isinstance(node, ast.BinOp):
        return _is_text(node.left) or _is_text(node.right)
    return isinstance(node, ast.Call) and get_call_name(node) in {"str", "repr"}


def _appended(node: ast.AST) -> Tuple[str, ast.expr] | None:
    """``(name, added value)`` for ``name += value`` and ``name = name + value``."""
    if isinstance(node, ast.AugAssign) and isinstance(node.op, ast.Add) and isinstance(node.target, ast.Name):
        return node.target.id, node.value
    if isinstance(node, ast.Assign) and isinstance(node.value, ast.BinOp) and isinstance(node.value.op, ast.Add):
        first = node.value
        while isinstance(first, ast.BinOp):
            first = first.left
        targets = [target.id for target in node.targets if isinstance(target, ast.Name)]
        if isinstance(first, ast.Name) and first.id in targets:
            return first.id, node.value
    return None


def _grows_across_iterations(name: str, loop: ast.AST) -> bool:
    """False when the loop gives *name* a fresh value each iteration."""
    for node in owned_nodes(loop):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and name in bound_names(node) and not _appended(node):
            return False
    return name not in bound_names(loop)


def _starts_as_text(name: str, scope: ast.AST) -> bool:
    return any(
        isinstance(node, (ast.Assign, ast.AnnAssign))
        and name in bound_names(node)
        and node.value is not None
        and _is_text(node.value)
        for node in owned_nodes(scope)
    )


def find_string_building(ctx: RuleContext, contexts: List[NodeContext], tree: ast.AST) -> Iterator[PerformanceIssue]:
    """A string that grows by concatenation across the iterations of a loop."""
    for each in contexts:
        pair = _appended(each.node) if each.loops else None
        if pair is None or not _grows_across_iterations(pair[0], each.loops[-1]):
            continue
        if not (_is_text(pair[1]) or _starts_as_text(pair[0], each.function or tree)):
            continue
        yield ctx.issue(
            each.node,
            PerformanceIssueType.EXCESSIVE_STRING_CONCAT,
            PerformanceSeverity.MEDIUM,
            f"String '{pair[0]}' built by concatenation in a loop",
            "Use list.append() and ''.join() for string building",
            "O(n²)",
            "High memory allocation overhead",
            0.8,
            optimized_code="parts = []; for x in items: parts.append(x); result = ''.join(parts)",
        )
