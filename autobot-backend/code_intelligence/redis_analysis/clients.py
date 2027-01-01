# Copyright 2025-2027 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which names in a file hold a Redis client, and whether it blocks (#24524).

The type comes from the factory a name is assigned from. A name that is only
called like a client (``redis_client`` as a parameter) is a client of unknown type.
"""

import ast
import re
from typing import Dict, Set, Tuple

from code_intelligence.shared.ast_names import get_call_name
from code_intelligence.shared.scope_walk import NodeContext, dotted_name, pipeline_names

BLOCKING_CLIENT, ASYNC_CLIENT, UNTYPED_CLIENT = "sync", "async", "unknown"

_CLIENT_NAME_RE = re.compile(r"(^|_)(redis|redis_client|redis_conn|redis_db)$")
_SYNC_GETTER_RE = re.compile(r"get_\w+_redis$")
_NOT_A_CLIENT = (ast.Dict, ast.List, ast.Set, ast.Tuple, ast.DictComp, ast.ListComp, ast.Constant)


def _getter_kind(call: ast.Call) -> str:
    """Type asked of ``get_redis_client``: its first argument is ``async_client``."""
    given = [kw.value for kw in call.keywords if kw.arg == "async_client"] + call.args[:1]
    if not given:
        return BLOCKING_CLIENT
    if isinstance(given[0], ast.Constant):
        return ASYNC_CLIENT if given[0].value else BLOCKING_CLIENT
    return UNTYPED_CLIENT


def _factory_kind(value: ast.expr) -> str | None:
    """The type of client *value* creates, or ``None`` when it creates none."""
    if isinstance(value, ast.Await):
        return ASYNC_CLIENT if _factory_kind(value.value) else None
    if isinstance(value, (ast.BoolOp, ast.IfExp)):
        parts = value.values if isinstance(value, ast.BoolOp) else [value.body, value.orelse]
        return next((kind for kind in map(_factory_kind, parts) if kind), None)
    if not isinstance(value, ast.Call):
        return None
    name = get_call_name(value) or ""
    *owners, last = name.split(".")
    if last == "get_redis_client":
        return _getter_kind(value)
    if last == "get_async_redis_client":
        return ASYNC_CLIENT
    if _SYNC_GETTER_RE.search(last):
        return BLOCKING_CLIENT
    if last in {"Redis", "StrictRedis", "from_url"} and any("redis" in owner.lower() for owner in owners):
        is_async = any(owner in {"aioredis", "asyncio", "async_redis"} for owner in owners)
        return ASYNC_CLIENT if is_async else BLOCKING_CLIENT
    return None


class RedisClients:
    """Client and pipeline names of one module, by the function that binds them."""

    def __init__(self, tree: ast.AST, contexts: list[NodeContext]):
        """Record every assignment of a client factory's result."""
        self._kinds: Dict[Tuple[int, str], str | None] = {}
        self.pipelines: Set[str] = pipeline_names(tree)
        self._sync_pipelines: Set[str] = set()
        for each in contexts:
            if isinstance(each.node, ast.Assign):
                for target in each.node.targets:
                    self._bind(each.function, target, each.node.value)
        for each in contexts:
            if isinstance(each.node, ast.Assign):
                self._bind_pipeline(each.function, each.node)

    @staticmethod
    def _key(function: ast.AST | None, name: str) -> Tuple[int, str]:
        """An attribute is shared by the whole module; a plain name belongs to its function."""
        return (0 if "." in name or function is None else id(function)), name

    def _bind(self, function: ast.AST | None, target: ast.expr, value: ast.expr) -> None:
        name = dotted_name(target)
        if name is None:
            return
        kind = _factory_kind(value)
        if kind or isinstance(value, _NOT_A_CLIENT):
            self._kinds[self._key(function, name)] = kind

    def _bind_pipeline(self, function: ast.AST | None, node: ast.Assign) -> None:
        value = node.value
        if not isinstance(value, ast.Call) or not isinstance(value.func, ast.Attribute):
            return
        if value.func.attr == "pipeline" and self.kind(function, value.func.value) == BLOCKING_CLIENT:
            self._sync_pipelines.update(filter(None, map(dotted_name, node.targets)))

    def _lookup(self, function: ast.AST | None, name: str) -> Tuple[bool, str | None]:
        for key in (self._key(function, name), (0, name)):
            if key in self._kinds:
                return True, self._kinds[key]
        return False, None

    def kind(self, function: ast.AST | None, receiver: ast.expr) -> str | None:
        """``BLOCKING_CLIENT``, ``ASYNC_CLIENT`` or ``UNTYPED_CLIENT`` for a client, ``None`` for anything else."""
        name = dotted_name(receiver)
        if name is None:
            return _factory_kind(receiver)
        if name in self.pipelines:
            return None
        bound, kind = self._lookup(function, name)
        if bound:
            return kind
        return UNTYPED_CLIENT if _CLIENT_NAME_RE.search(name.rsplit(".", 1)[-1].lower()) else None

    def is_sync_pipeline(self, receiver: ast.expr) -> bool:
        """True for a pipeline made from a synchronous client."""
        return dotted_name(receiver) in self._sync_pipelines
