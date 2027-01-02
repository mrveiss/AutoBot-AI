# Copyright 2025-2027 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Commands and clients used in a way that costs: KEYS, no expiry, blocking calls."""

import ast
from typing import Dict, List, Set

from code_intelligence.shared.ast_names import get_call_name, get_source_segment
from code_intelligence.shared.scope_walk import NodeContext

from .clients import BLOCKING_CLIENT, RedisClients
from .operations import REDIS_COMMANDS
from .types import OptimizationSeverity, RedisOperation, RedisOptimizationResult, RedisOptimizationType

_EXPIRY_KEYWORDS = frozenset({"ex", "px", "exat", "pxat", "keepttl"})
_EXPIRE_COMMANDS = frozenset({"expire", "pexpire", "expireat"})
# Commands that wait for the server, beyond those tracked for batching.
_BLOCKING_COMMANDS = (REDIS_COMMANDS - {"pipeline", "multi", "type", "append"}) | frozenset(
    {"scan_iter", "hscan", "sscan", "zscan", "publish", "eval", "evalsha"}
)


def _single(
    kind: RedisOptimizationType, severity: OptimizationSeverity, file_path: str, line: int, **fields
) -> RedisOptimizationResult:
    fields.setdefault("line_end", line)
    return RedisOptimizationResult(
        optimization_type=kind, severity=severity, file_path=file_path, line_start=line, **fields
    )


def find_keys_usage(file_path: str, operations: List[RedisOperation]) -> List[RedisOptimizationResult]:
    """``KEYS`` walks the whole keyspace while every other client waits."""
    return [
        _single(
            RedisOptimizationType.INEFFICIENT_SCAN,
            OptimizationSeverity.HIGH,
            file_path,
            op.line_number,
            description="KEYS command used - blocks Redis server during execution",
            suggestion="Use SCAN for non-blocking iteration over keys",
            estimated_improvement="Non-blocking operation, prevents Redis stalls",
            current_code=op.context,
            optimized_code="async for key in redis.scan_iter(match='pattern*'):",
            operations_affected=[op],
            metrics={"blocking_command": True},
        )
        for op in operations
        if op.operation == "keys"
    ]


def _has_expiry(op: RedisOperation, operations: List[RedisOperation]) -> bool:
    call = op.node
    if len(call.args) > 2 or any(kw.arg in _EXPIRY_KEYWORDS or kw.arg is None for kw in call.keywords):
        return True
    return any(
        other.operation in _EXPIRE_COMMANDS
        and other.scope == op.scope
        and other.node.args
        and call.args
        and ast.dump(other.node.args[0]) == ast.dump(call.args[0])
        for other in operations
    )


def find_missing_expiry(file_path: str, operations: List[RedisOperation]) -> List[RedisOptimizationResult]:
    """``SET`` with no lifetime on the call or on the key later in the function."""
    return [
        _single(
            RedisOptimizationType.MISSING_EXPIRY,
            OptimizationSeverity.INFO,
            file_path,
            op.line_number,
            description="SET operation without explicit TTL/expiry",
            suggestion="Consider adding ex=<seconds> to prevent unbounded memory growth",
            estimated_improvement="Prevents memory leaks from orphaned keys",
            current_code=op.context,
            operations_affected=[op],
            metrics={"has_expiry": False},
        )
        for op in operations
        if op.operation == "set" and not _has_expiry(op, operations)
    ]


def find_hash_candidates(file_path: str, operations: List[RedisOperation]) -> List[RedisOptimizationResult]:
    """Three or more string keys that share a literal prefix."""
    prefixes: Dict[str, List[RedisOperation]] = {}
    for op in operations:
        if op.key_pattern and op.operation in {"get", "set"}:
            prefix = op.key_pattern.split(":")[0].split("{")[0]
            if prefix:
                prefixes.setdefault(prefix, []).append(op)
    return [
        _single(
            RedisOptimizationType.STRING_TO_HASH,
            OptimizationSeverity.LOW,
            file_path,
            ops[0].line_number,
            line_end=ops[-1].line_number,
            description=f"Multiple string keys with prefix '{prefix}:' could be a Hash",
            suggestion=f"Consider using HSET/HGET with key '{prefix}' instead. Reduces memory overhead.",
            estimated_improvement="~30-50% memory reduction for related keys",
            operations_affected=ops,
            metrics={"related_keys": len(ops), "prefix": prefix},
        )
        for prefix, ops in prefixes.items()
        if len(ops) >= 3
    ]


def _is_constructor(call: ast.Call) -> bool:
    *owners, last = (get_call_name(call) or "").split(".")
    return last in {"Redis", "StrictRedis"} and any("redis" in owner.lower() for owner in owners)


def find_direct_connections(
    file_path: str, contexts: List[NodeContext], source_lines: List[str]
) -> List[RedisOptimizationResult]:
    """``redis.Redis()`` built outside the shared client factory."""
    if "redis_client.py" in file_path:
        return []
    return [
        _single(
            RedisOptimizationType.CONNECTION_PER_REQUEST,
            OptimizationSeverity.HIGH,
            file_path,
            each.node.lineno,
            description="Direct redis.Redis() instantiation - violates canonical pattern",
            suggestion="Use get_redis_client() from autobot_shared.redis_client. Provides pooling and monitoring.",
            estimated_improvement="Connection reuse, automatic retry, health monitoring",
            current_code=get_source_segment(source_lines, each.node.lineno, each.node.lineno + 2),
            optimized_code=(
                "from autobot_shared.redis_client import get_redis_client\n" "redis = get_redis_client(database='main')"
            ),
            metrics={"violates_canonical_pattern": True},
        )
        for each in contexts
        if isinstance(each.node, ast.Call) and _is_constructor(each.node)
    ]


def _blocks(call: ast.Call, function: ast.AST, clients: RedisClients) -> bool:
    if not isinstance(call.func, ast.Attribute):
        return False
    command, receiver = call.func.attr, call.func.value
    if command == "execute" and clients.is_sync_pipeline(receiver):
        return True
    return command in _BLOCKING_COMMANDS and clients.kind(function, receiver) == BLOCKING_CLIENT


def find_blocking_redis_calls(
    file_path: str, contexts: List[NodeContext], clients: RedisClients, source_lines: List[str]
) -> List[RedisOptimizationResult]:
    """Un-awaited commands on a synchronous client inside an ``async def``."""
    awaited: Set[int] = {id(each.node.value) for each in contexts if isinstance(each.node, ast.Await)}
    return [
        _single(
            RedisOptimizationType.BLOCKING_IN_ASYNC,
            OptimizationSeverity.HIGH,
            file_path,
            each.node.lineno,
            description=f"Synchronous Redis '{each.node.func.attr}' blocks the event loop in async function",
            suggestion="Use async Redis client: redis = await get_async_redis_client(database='main')",
            estimated_improvement="Non-blocking async I/O, better concurrency",
            current_code=get_source_segment(source_lines, each.node.lineno, each.node.lineno),
            metrics={"blocking_calls": 1},
        )
        for each in contexts
        if isinstance(each.function, ast.AsyncFunctionDef)
        and isinstance(each.node, ast.Call)
        and id(each.node) not in awaited
        and _blocks(each.node, each.function, clients)
    ]
