# Copyright 2025-2027 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every Redis command a module sends, with the function and loop around it."""

import ast
from typing import List

from code_intelligence.shared.scope_walk import NodeContext, dotted_name

from .clients import RedisClients
from .types import RedisOperation

REDIS_COMMANDS = frozenset("""get set mget mset getset setnx setex psetex incr incrby incrbyfloat decr decrby append
    hget hset hmget hmset hgetall hdel hexists hincrby hincrbyfloat hkeys hvals hlen hsetnx
    lpush rpush lpop rpop lrange llen lindex lset lrem ltrim blpop brpop
    sadd srem smembers sismember scard sunion sinter sdiff spop srandmember
    zadd zrem zscore zrank zrange zrevrange zrangebyscore zcard zincrby zcount
    exists delete expire expireat ttl pttl keys scan type rename
    ping pipeline execute watch multi exec""".split())


def _key_pattern(call: ast.Call) -> str | None:
    """The literal shape of the first argument, with ``{...}`` for interpolations."""
    first = call.args[0] if call.args else None
    if isinstance(first, ast.Constant):
        return str(first.value)
    if isinstance(first, ast.JoinedStr):
        return "".join(str(v.value) if isinstance(v, ast.Constant) else "{...}" for v in first.values)
    return None


def _operation(each: NodeContext, source_lines: List[str]) -> RedisOperation:
    call = each.node
    start = max(0, call.lineno - 3)
    return RedisOperation(
        operation=call.func.attr.lower(),
        line_number=call.lineno,
        key_pattern=_key_pattern(call),
        is_async=isinstance(each.function, ast.AsyncFunctionDef),
        in_loop=bool(each.loops),
        context="\n".join(source_lines[start : call.lineno + 2]),
        scope=id(each.function) if each.function else 0,
        loop=id(each.loops[-1]) if each.loops else 0,
        node=call,
    )


def collect_operations(
    contexts: List[NodeContext], clients: RedisClients, source_lines: List[str]
) -> List[RedisOperation]:
    """Commands called on a client; commands staged on a pipeline are not sent by their call."""
    operations = []
    for each in contexts:
        call = each.node
        if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
            continue
        if call.func.attr.lower() not in REDIS_COMMANDS or dotted_name(call.func.value) in clients.pipelines:
            continue
        if clients.kind(each.function, call.func.value):
            operations.append(_operation(each, source_lines))
    return operations
