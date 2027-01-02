# Copyright 2025-2027 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Commands that could travel together: in a loop, or one after another in a block."""

import ast
from typing import Dict, List, Tuple

from code_intelligence.shared.scope_walk import independent_runs

from .examples import loop_example, pipeline_example
from .types import OptimizationSeverity, RedisOperation, RedisOptimizationResult, RedisOptimizationType

_GET_OPERATIONS = frozenset({"get", "hget", "mget"})
_SET_OPERATIONS = frozenset({"set", "hset"})
# No round trip per item: the command takes many, walks a cursor, or only sets up.
_NOT_PER_ITEM = frozenset({"mget", "mset", "hmget", "scan", "pipeline", "multi", "watch"})


def _loop_result(file_path: str, operation: str, ops: List[RedisOperation]) -> RedisOptimizationResult:
    return RedisOptimizationResult(
        optimization_type=RedisOptimizationType.LOOP_OPERATIONS,
        severity=OptimizationSeverity.HIGH,
        file_path=file_path,
        line_start=ops[0].line_number,
        line_end=ops[-1].line_number,
        description=f"Redis '{operation}' operation inside loop - causes N network round-trips",
        suggestion=(
            "Collect keys outside loop, use pipeline() or MGET/MSET batch operations. "
            "Example: Use 'async with redis.pipeline() as pipe:' before loop"
        ),
        estimated_improvement="O(N) -> O(1) network round-trips",
        current_code=ops[0].context,
        optimized_code=loop_example(operation),
        operations_affected=ops,
        metrics={"operation_count": len(ops), "severity_multiplier": "N (loop iterations)"},
    )


def find_loop_operations(file_path: str, operations: List[RedisOperation]) -> List[RedisOptimizationResult]:
    """One finding per command and innermost loop."""
    grouped: Dict[Tuple[int, str], List[RedisOperation]] = {}
    for op in operations:
        if not op.in_loop or op.operation in _NOT_PER_ITEM:
            continue
        if any(isinstance(arg, ast.Starred) for arg in op.node.args):
            continue
        grouped.setdefault((op.loop, op.operation), []).append(op)
    return [_loop_result(file_path, operation, ops) for (_, operation), ops in grouped.items()]


def _sequential_result(
    file_path: str, ops: List[RedisOperation], source_lines: List[str], label: str
) -> RedisOptimizationResult:
    reading = label == "GET"
    return RedisOptimizationResult(
        optimization_type=(RedisOptimizationType.SEQUENTIAL_GETS if reading else RedisOptimizationType.SEQUENTIAL_SETS),
        severity=OptimizationSeverity.MEDIUM,
        file_path=file_path,
        line_start=ops[0].line_number,
        line_end=ops[-1].line_number,
        description=f"Found {len(ops)} sequential {label} operations that can be pipelined",
        suggestion=f"Use Redis pipeline or M{label} for batching these {'reads' if reading else 'writes'}",
        estimated_improvement=f"~{len(ops) - 1} fewer network round-trips",
        current_code="\n".join(source_lines[ops[0].line_number - 1 : ops[-1].line_number]),
        optimized_code=pipeline_example("get" if reading else "set"),
        operations_affected=ops,
        metrics={"operation_count": len(ops), "potential_latency_reduction_ms": (len(ops) - 1) * 2},
    )


def _statement_call(statement: ast.stmt) -> ast.Call | None:
    """The call a plain ``x = [await] f()`` or ``[await] f()`` statement consists of."""
    if not isinstance(statement, (ast.Assign, ast.Expr)):
        return None
    value = statement.value.value if isinstance(statement.value, ast.Await) else statement.value
    return value if isinstance(value, ast.Call) else None


def find_sequential_operations(
    file_path: str, tree: ast.AST, operations: List[RedisOperation], source_lines: List[str]
) -> List[RedisOptimizationResult]:
    """Neighbouring reads, or writes, of which none needs an earlier one's result."""
    results = []
    for label, wanted in (("GET", _GET_OPERATIONS), ("SET", _SET_OPERATIONS)):
        by_call = {id(op.node): op for op in operations if op.operation in wanted and not op.in_loop}

        def _call_of(statement: ast.stmt) -> ast.Call | None:
            call = _statement_call(statement)
            return call if id(call) in by_call else None

        for run in independent_runs(tree, _call_of, 2):
            results.append(_sequential_result(file_path, [by_call[id(c)] for _, c in run], source_lines, label))
    return results
