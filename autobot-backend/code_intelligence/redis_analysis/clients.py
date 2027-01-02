# Copyright 2025-2027 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which names in a file hold a Redis client, and whether it blocks (#24524).

The type comes from the factory a name is assigned from, directly, through another
name, or through a function or method of the same file that returns it. A name is a
client if any assignment makes it one. A name that is only called like a client
(``redis_client`` as a parameter) is a client of unknown type.
"""

import ast
import re
from typing import Dict, Set, Tuple

from code_intelligence.shared.ast_names import get_call_name
from code_intelligence.shared.scope_walk import NodeContext, dotted_name, pipeline_names

BLOCKING_CLIENT, ASYNC_CLIENT, UNTYPED_CLIENT = "sync", "async", "unknown"

# ``redis`` alone or followed by what it is or which database it is for, never ``redis_url`` or ``redis_config``.
_CLIENT_NAME_RE = re.compile(
    r"(^|_)redis(_(client|conn|connection|db|main|analytics|cache|sessions|knowledge|metrics|vectors|logs|"
    r"workflows|locks|prompts))?(_client)?$"
)
# A getter of this name from elsewhere hands out a client whose type the file does not show.
_BARE_GETTERS = frozenset({"get_redis", "_get_redis"})
_SYNC_GETTER_RE = re.compile(r"get_\w+_redis$")
_NOT_A_CLIENT = (ast.Dict, ast.List, ast.Set, ast.Tuple, ast.DictComp, ast.ListComp)


def _getter_kind(call: ast.Call) -> str:
    """Type asked of ``get_redis_client``: its first argument is ``async_client``."""
    given = [kw.value for kw in call.keywords if kw.arg == "async_client"] + call.args[:1]
    if not given:
        return BLOCKING_CLIENT
    if isinstance(given[0], ast.Constant):
        return ASYNC_CLIENT if given[0].value else BLOCKING_CLIENT
    return UNTYPED_CLIENT


def _factory_kind(call: ast.Call) -> str | None:
    """The type of client the factory *call* creates, or ``None`` when it is none."""
    *owners, last = (get_call_name(call) or "").split(".")
    if last == "get_redis_client":
        return _getter_kind(call)
    if last == "get_async_redis_client":
        return ASYNC_CLIENT
    if _SYNC_GETTER_RE.search(last):
        return BLOCKING_CLIENT
    if last in {"Redis", "StrictRedis", "from_url"} and any("redis" in owner.lower() for owner in owners):
        is_async = any(owner in {"aioredis", "asyncio", "async_redis"} for owner in owners)
        return ASYNC_CLIENT if is_async else BLOCKING_CLIENT
    return None


def _one_kind(kinds: Set[str]) -> str:
    """One type only when every assignment agrees: where both are possible, nothing blocks for sure."""
    return next(iter(kinds)) if len(kinds) == 1 else UNTYPED_CLIENT


def _classes_of(tree: ast.AST) -> Dict[int, int]:
    """``id(function) -> id(class)`` for every method."""
    return {
        id(method): id(node)
        for node in ast.walk(tree)
        if isinstance(node, ast.ClassDef)
        for method in node.body
        if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def _local_names(contexts: list[NodeContext]) -> Dict[int, Set[str]]:
    """``id(function) -> plain names it binds``: parameters and targets, without ``global`` ones."""
    bound: Dict[int, Set[str]] = {}
    shared: Dict[int, Set[str]] = {}
    for each in contexts:
        if each.function is None:
            continue
        node = each.node
        if isinstance(node, ast.arg):
            bound.setdefault(id(each.function), set()).add(node.arg)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            bound.setdefault(id(each.function), set()).add(node.id)
        elif isinstance(node, ast.Global):
            shared.setdefault(id(each.function), set()).update(node.names)
    return {function: names - shared.get(function, set()) for function, names in bound.items()}


class RedisClients:
    """Client and pipeline names of one module, by the function or class that binds them."""

    def __init__(self, tree: ast.AST, contexts: list[NodeContext]):
        """Follow client factories through assignments and returns until nothing new appears."""
        self._classes = _classes_of(tree)
        self._kinds: Dict[Tuple[int, str], Set[str]] = {}
        self._returns: Dict[Tuple[int, str], Set[str]] = {}
        self._not_clients: Set[Tuple[int, str]] = set()
        self._locals = _local_names(contexts)
        self._defined = {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        self.pipelines: Set[str] = pipeline_names(tree)
        self._sync_pipelines: Set[str] = set()
        assigned = [pair for each in contexts for pair in self._assigned(each)]
        returned = [
            (each.function, each.node.value)
            for each in contexts
            if isinstance(each.node, ast.Return) and each.node.value is not None
            if isinstance(each.function, (ast.FunctionDef, ast.AsyncFunctionDef))
        ]
        while self._follow(assigned, returned):
            pass
        for function, name, value in assigned:
            self._bind_pipeline(function, name, value)

    @staticmethod
    def _assigned(each: NodeContext) -> list:
        node = each.node
        if not isinstance(node, (ast.Assign, ast.AnnAssign)) or node.value is None:
            return []
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        names = filter(None, map(dotted_name, targets))
        return [(each.function, name, node.value) for name in names]

    def _follow(self, assigned: list, returned: list) -> bool:
        """One pass over assignments and returns; True when it learned something."""
        learned = False
        for function, name, value in assigned:
            key = self._key(function, name)
            if isinstance(value, _NOT_A_CLIENT):
                self._not_clients.add(key)
            learned |= self._learn(self._kinds, key, self._kinds_of(function, value))
        for function, value in returned:
            key = (self._classes.get(id(function), 0), function.name)
            learned |= self._learn(self._returns, key, self._kinds_of(function, value))
        return learned

    @staticmethod
    def _learn(table: Dict[Tuple[int, str], Set[str]], key: Tuple[int, str], kinds: Set[str]) -> bool:
        if kinds <= table.get(key, set()):
            return False
        table.setdefault(key, set()).update(kinds)
        return True

    def _key(self, function: ast.AST | None, name: str) -> Tuple[int, str]:
        """``self.x`` belongs to the class, another attribute to the module, a plain name to its function."""
        if name.startswith(("self.", "cls.")):
            return self._classes.get(id(function), 0), name
        return (0 if "." in name or function is None else id(function)), name

    def _kinds_of(self, function: ast.AST | None, value: ast.expr) -> Set[str]:
        """Every type of client *value* can be; empty when it is not known to be one."""
        if isinstance(value, ast.Await):
            inner = value.value
            if isinstance(inner, ast.Call) and _factory_kind(inner):
                return {ASYNC_CLIENT}
            return self._kinds_of(function, inner)
        if isinstance(value, (ast.BoolOp, ast.IfExp)):
            parts = value.values if isinstance(value, ast.BoolOp) else [value.body, value.orelse]
            return set().union(*(self._kinds_of(function, part) for part in parts))
        if isinstance(value, ast.Call):
            kind = _factory_kind(value)
            return {kind} if kind else self._wrapper_kinds(function, value) or self._outside_getter(value)
        name = dotted_name(value)
        return self._lookup(function, name) if name else set()

    def _outside_getter(self, call: ast.Call) -> Set[str]:
        last = (get_call_name(call) or "").rsplit(".", 1)[-1]
        return {UNTYPED_CLIENT} if last in _BARE_GETTERS - self._defined else set()

    def _wrapper_kinds(self, function: ast.AST | None, call: ast.Call) -> Set[str]:
        """What a function of this file, or a method of this class, returns."""
        owner, _, method = (get_call_name(call) or "").rpartition(".")
        if not owner and isinstance(call.func, ast.Name):
            return self._returns.get((0, method), set())
        if owner in {"self", "cls"}:
            return self._returns.get((self._classes.get(id(function), 0), method), set())
        return set()

    def _bind_pipeline(self, function: ast.AST | None, name: str, value: ast.expr) -> None:
        if not isinstance(value, ast.Call) or not isinstance(value.func, ast.Attribute):
            return
        if value.func.attr == "pipeline" and self.kind(function, value.func.value) == BLOCKING_CLIENT:
            self._sync_pipelines.add(name)

    def _lookup(self, function: ast.AST | None, name: str) -> Set[str]:
        """The module's binding of *name* counts only where the function does not bind it itself."""
        own = self._kinds.get(self._key(function, name))
        if own or name in self._locals.get(id(function), set()):
            return own or set()
        return self._kinds.get((0, name), set())

    def kind(self, function: ast.AST | None, receiver: ast.expr) -> str | None:
        """``BLOCKING_CLIENT``, ``ASYNC_CLIENT`` or ``UNTYPED_CLIENT`` for a client, else ``None``."""
        name = dotted_name(receiver)
        if name is None:
            kinds = self._kinds_of(function, receiver)
            return _one_kind(kinds) if kinds else None
        if name in self.pipelines:
            return None
        kinds = self._lookup(function, name)
        if kinds:
            return _one_kind(kinds)
        if self._key(function, name) in self._not_clients:
            return None
        return UNTYPED_CLIENT if _CLIENT_NAME_RE.search(name.rsplit(".", 1)[-1].lower()) else None

    def is_sync_pipeline(self, receiver: ast.expr) -> bool:
        """True for a pipeline made from a synchronous client."""
        return dotted_name(receiver) in self._sync_pipelines
