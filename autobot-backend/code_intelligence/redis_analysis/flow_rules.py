# Copyright 2025-2027 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A value read and then written back within one function: atomicity and cache fills."""

import ast
from typing import List, Set

from autobot_shared.ast_own_scope import owned_nodes
from code_intelligence.shared.ast_names import get_call_name
from code_intelligence.shared.scope_walk import bound_names, flowing_names, read_names

from .examples import lua_example, stampede_example
from .types import OptimizationSeverity, RedisOperation, RedisOptimizationResult, RedisOptimizationType

_READS = frozenset({"get", "hget"})
_WRITES = frozenset({"set", "hset"})


def _assigned_to(nodes: List[ast.AST], call: ast.Call) -> Set[str]:
    """Names that receive the result of *call*, also through ``int(...)`` or ``json.loads(...)``."""
    for node in nodes:
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
            if any(child is call for child in ast.walk(node.value)):
                return bound_names(node)
    return set()


def _same_key(read: RedisOperation, write: RedisOperation) -> bool:
    if not read.node.args or not write.node.args:
        return False
    parts = [(ast.dump(op.node.func.value), ast.dump(op.node.args[0])) for op in (read, write)]
    return parts[0] == parts[1]


def _writes_back(write: ast.Call, names: Set[str]) -> bool:
    """True when what is written was computed from what was read."""
    values = [*write.args[1:], *(keyword.value for keyword in write.keywords)]
    return any(read_names(value) & names for value in values)


def _tests_for_a_miss(nodes: List[ast.AST], names: Set[str]) -> bool:
    return any(isinstance(node, (ast.If, ast.IfExp)) and read_names(node.test) & names for node in nodes)


def _gives_up(statement: ast.stmt, names: Set[str]) -> bool:
    if isinstance(statement, ast.Return):
        return statement.value is None or not read_names(statement.value) & names
    return isinstance(statement, ast.Raise)


def _refuses_a_hit(nodes: List[ast.AST], names: Set[str]) -> bool:
    """``if existing: raise`` or a ``return`` that hands nothing read back: check-then-set, no cache fill."""
    return any(
        isinstance(node, ast.If)
        and read_names(node.test) & names
        and any(_gives_up(statement, names) for statement in node.body)
        for node in nodes
    )


def _takes_a_lock(nodes: List[ast.AST]) -> bool:
    for node in nodes:
        if isinstance(node, ast.Call):
            name = (get_call_name(node) or "").lower()
            if "lock" in name or "mutex" in name or name.endswith("setnx"):
                return True
            if any(keyword.arg == "nx" for keyword in node.keywords):
                return True
    return False


def _finding(
    file_path: str, read: RedisOperation, write: RedisOperation, source_lines: List[str], **said
) -> RedisOptimizationResult:
    """A finding over the lines from the read to the write."""
    return RedisOptimizationResult(
        severity=OptimizationSeverity.MEDIUM,
        file_path=file_path,
        line_start=read.line_number,
        line_end=write.line_number,
        current_code="\n".join(source_lines[read.line_number - 1 : write.line_number]),
        operations_affected=[read, write],
        **said,
    )


def _result(
    file_path: str, read: RedisOperation, write: RedisOperation, source_lines: List[str], stampede: bool
) -> RedisOptimizationResult:
    if stampede:
        return _finding(
            file_path,
            read,
            write,
            source_lines,
            optimization_type=RedisOptimizationType.CACHE_STAMPEDE_RISK,
            description="Potential cache stampede pattern: GET miss -> compute -> SET without lock",
            suggestion="Use distributed lock (SETNX) or probabilistic early expiration. "
            "Consider redis-py's lock() context manager.",
            estimated_improvement="Prevents thundering herd on cache miss",
            optimized_code=stampede_example(),
            metrics={"risk_type": "cache_stampede"},
        )
    return _finding(
        file_path,
        read,
        write,
        source_lines,
        optimization_type=RedisOptimizationType.READ_MODIFY_WRITE,
        description="Read-modify-write pattern detected (GET followed by SET)",
        suggestion="Consider using Lua script for atomic operation, or "
        "WATCH/MULTI/EXEC transaction, or built-in atomic commands like INCR, GETSET",
        estimated_improvement="Eliminates race condition window, atomic operation",
        optimized_code=lua_example(),
        metrics={"race_window_lines": write.line_number - read.line_number},
    )


def _classify(
    file_path: str, read: RedisOperation, write: RedisOperation, nodes: List[ast.AST], source_lines: List[str]
) -> RedisOptimizationResult | None:
    """Writing back a changed or checked value is a race; filling a missed key unlocked is a stampede."""
    names = flowing_names(nodes, _assigned_to(nodes, read.node))
    inline = any(child is read.node for child in ast.walk(write.node))
    if inline or _writes_back(write.node, names):
        return _result(file_path, read, write, source_lines, stampede=False)
    if not _tests_for_a_miss(nodes, names) or _takes_a_lock(nodes):
        return None
    return _result(file_path, read, write, source_lines, stampede=not _refuses_a_hit(nodes, names))


def find_read_then_write(
    file_path: str, tree: ast.AST, operations: List[RedisOperation], source_lines: List[str]
) -> List[RedisOptimizationResult]:
    """Each read with the first later write of the same key in the same function."""
    functions = {id(n): n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    results = []
    for read in (op for op in operations if op.operation in _READS):
        write = next(
            (
                op
                for op in operations
                if op.operation in _WRITES and op.scope == read.scope and op.line_number >= read.line_number
                if _same_key(read, op)
            ),
            None,
        )
        if write is None:
            continue
        nodes = list(owned_nodes(functions.get(read.scope, tree)))
        result = _classify(file_path, read, write, nodes, source_lines)
        if result:
            results.append(result)
    return results
