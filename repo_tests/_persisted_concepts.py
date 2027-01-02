# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which persisted concepts a module creates, read from its syntax tree (#17450).

WHAT COUNTS AS A CONCEPT
------------------------
* ``redis <family>``: a key a Redis write names. The receiver and the write methods are those of
  ``_store_writes`` plus counters, scripts, and names bound from a ``*redis*`` call or
  annotated ``Redis``. The family is the key with every runtime part written as ``*``; a prefix
  read from the environment counts as its literal default.
* ``redis ?<path>``: the module writes a key that cannot be read, or whose family starts with
  ``*`` (it would merge unrelated concepts).
* ``table <name>``: ``__tablename__``, ``Table(name, metadata)`` or a ``CREATE TABLE`` string,
  outside ``migrations/`` and ``alembic/``.
* ``process <path>:<name>``: a container that outlives a request and gets entries inside a
  function: a module-level name, a class-level one, or an attribute of a class the same module
  keeps one instance of (module-level instance, ``global``, ``lazy_singleton``, cached getter,
  ``_instance``). Left out: a set of task handles (``add_done_callback(x.discard)``), a map of
  locks, and a registry filled only at import (every filler is a decorator or a module-level call
  in this module, or a ``register*`` that stores a ``type[...]``).

WHAT FAILS
----------
Every concept above whose modules are not all ``write_sites`` of a ``store_authority`` entry, unless
it is listed as a true cache in ``_persisted_caches``. The ones that predate the guard are on a
shrink-only backlog.

No concept carries a line number or a function name, so a moved line or a renamed function changes
nothing. Product code only (:func:`concept_scope`): not tests or ``testkit/``, and not the repository's own
top-level ``tools/``, ``pipeline-scripts/`` or ``docs/``. A ``tools/`` package further down is product code.

Budget reservations (#17450 criterion 3) are not among them: no code holds an amount before a
model call and settles it afterwards. The budget gates read the spend counters and charge after
the call (#17390), and those counters are concepts here like any other.

WHAT THIS CANNOT SEE
--------------------
* A declaration covers its whole module: a new concept in an already declared module passes.
* A concept on the backlog may gain a further writer in another module and stays one entry.
* Whether a container is a cache or a record that would be missed: the author says so, with a reason.
* Whether an unreadable key is new or an existing one rewritten: a module's first one is a finding.
* A further unreadable key in a module already listed as ``redis ?<path>``.
* A Redis client under a name none of the above rules reaches, a client passed to a helper that
  calls no listed method, and ``register_script`` objects.
* A table created only by a migration, a ``.sql`` file, or a name built at runtime. ChromaDB
  collections and files on disk are not concept kinds here.
* A singleton built in another module than its class, a container filled through an alias, and
  state held in scalars (a counter, a flag, an object that is not a container).
* Two concepts that share one key family are one concept.
* A process store removed together with its file pays, as a move, for a store of the same name or
  ``Class.attr`` in any other module, related or not.
"""

from __future__ import annotations

import ast
import re
from typing import Iterator, TypeGuard, cast

from repo_tests._persisted_processes import _may_hold_state, _process_concepts
from repo_tests._persisted_syntax import _assignments, _Functions, _last_name, _Module
from repo_tests._store_writes import _CANONICAL, _WRITES, _is_test, _receiver

from autobot_shared.store_authority_types import Store
from tools.lint import _parse_cache as parse_cache

_REDIS_METHODS = _WRITES[Store.REDIS][0] | frozenset(
    "incr incrby incrbyfloat hincrby hincrbyfloat hsetnx setnx mset msetnx zincrby getset psetex setrange "
    "setbit pfadd geoadd eval evalsha".split()
)
_REDIS_HINTS = _WRITES[Store.REDIS][1]
#: An annotation that names the client class itself, not a type whose name only contains it.
_REDIS_TYPE = re.compile(r"\bRedis(?:Cluster)?\b")
_CREATE_TABLE = re.compile(
    r"CREATE\s+(?:VIRTUAL\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[\"`\[]?([A-Za-z_]\w*)[\"`\]]?\s*(?:\(|USING\b)",
    re.IGNORECASE,
)
_MIGRATION_DIRS = frozenset({"migrations", "alembic"})
#: A family with fewer letters and digits than this names nothing (``*:*``).
_MIN_FAMILY_LETTERS = 3
#: How far a key is followed through names and key-builder functions.
_MAX_DEPTH = 4

# Text a module must spell before a kind of concept can be in it, so most are never parsed. Each
# pattern starts with a literal, which keeps the search far cheaper than the parse it saves.
_REDIS_TEXT = re.compile(rf"\.\s*(?:{'|'.join(sorted(_REDIS_METHODS))})\b")
_TABLE_CALL_TEXT = re.compile(r"Table\s*\(")
_CREATE_TEXT = re.compile(r"""create[\s"'\\n]+(?:virtual[\s"']+)?table""", re.IGNORECASE)
#: Calls that read a setting and fall back to a default, which then names the key family.
_ENV_READS = frozenset({"env_str", "getenv", "os.getenv", "environ.get", "os.environ.get"})
#: What a name only the running program knows is bound to: it spells ``*``.
_UNKNOWN = ast.Constant(value=None)
#: Test support and agent tooling, wherever it sits: none of it runs as part of the product.
_NOT_PRODUCT = frozenset({".claude", "testkit"})
#: The repository's own checks and examples, at the top level only: product packages are named ``tools`` too.
_NOT_PRODUCT_ROOTS = frozenset({"tools", "pipeline-scripts", "docs"})


def concept_scope(relative: str) -> bool:
    """Whether the tracked Python file at *relative* is product code whose stores must be known."""
    if _is_test(relative) or relative == _CANONICAL.as_posix():
        return False
    folders = relative.split("/")[:-1]
    return not (_NOT_PRODUCT & set(folders) or _NOT_PRODUCT_ROOTS & set(folders[:1]))


def _redis_names(module: _Module) -> set[str]:
    """Dotted names that hold a Redis client."""
    names = set()
    for target, value in _assignments(iter(module.nodes)):
        call = value.value if isinstance(value, ast.Await) else value
        if isinstance(call, ast.Call) and "redis" in _receiver(call.func):
            names.add(_receiver(target))
    for node in module.nodes:
        if isinstance(node, ast.arg) and node.annotation is not None:
            if _REDIS_TYPE.search(ast.unparse(node.annotation)):
                names.add(node.arg.lower())
        elif isinstance(node, ast.AnnAssign) and _REDIS_TYPE.search(ast.unparse(node.annotation)):
            names.add(_receiver(node.target))
    return names - {""}


def _key_of(method: str, args: list[ast.expr], keywords: list[ast.keyword]) -> ast.expr | None:
    position = 2 if method in ("eval", "evalsha") else 0
    if len(args) > position:
        return args[position]
    return next((k.value for k in keywords if k.arg in ("name", "key")), None)


def _redis_writes(nodes: list[ast.AST], names: set[str]) -> Iterator[ast.expr | None]:
    """The key expression of every Redis write among *nodes*."""

    def is_write(node: ast.AST) -> TypeGuard[ast.Attribute]:
        if not isinstance(node, ast.Attribute) or node.attr not in _REDIS_METHODS:
            return False
        receiver = _receiver(node.value)
        return receiver in names or any(hint in receiver for hint in _REDIS_HINTS)

    for node in nodes:
        if not isinstance(node, ast.Call):
            continue
        if is_write(node.func):  # narrowed for the attribute read below
            yield _key_of(node.func.attr, node.args, node.keywords)
        for index, arg in enumerate(node.args):  # asyncio.to_thread(redis.hset, key, ...)
            if is_write(arg):
                yield _key_of(arg.attr, node.args[index + 1 :], node.keywords)


def _owner_of(qualname: str) -> str:
    """The class a function sits in (``C`` for ``C.f``); empty for a module-level one."""
    return qualname.rsplit(".", 1)[0] if "." in qualname else ""


def _parameters(nodes: list[ast.AST]) -> dict[str, ast.expr]:
    """Every parameter among *nodes*: a caller's value, never the constant that shares its name."""
    return {n.arg: _UNKNOWN for n in nodes if isinstance(n, ast.arg) and n.arg not in ("self", "cls")}


def _is_unset_setting(node: ast.expr) -> bool:
    """An environment read with no literal default, which ``or`` then falls through."""
    return isinstance(node, ast.Call) and _receiver(node.func) in _ENV_READS and len(node.args) < 2


def _scoped(table: dict[str, dict], node: ast.AST, owner: str) -> ast.expr | None:
    """What *node* names, looked up in its own class or module, never in whichever class came last."""
    name = _last_name(node)
    if not isinstance(node, ast.Attribute):
        return table.get("", {}).get(name, table.get(owner, {}).get(name))
    base = _last_name(node.value)
    scope = owner if base in ("self", "cls") else base
    if name in table.get(scope, {}):
        return table[scope][name]
    others = [members[name] for members in table.values() if name in members]
    return others[0] if len(others) == 1 else None  # inherited or imported: only when unambiguous


class _Keys:
    """Turns a key expression into a family, following names the module itself binds."""

    def __init__(self, module: _Module) -> None:
        scopes: list[tuple[str, ast.Module | ast.ClassDef]] = [
            ("", module.tree),
            *((c.name, c) for c in module.classes),
        ]
        self.constants = {
            name: {_last_name(t): v for t, v in _assignments(iter(scope.body)) if _last_name(t)}
            for name, scope in scopes
        }
        self.builders: dict[str, dict] = {}
        self.arguments: dict[ast.AST, dict[str, ast.expr]] = {}
        for qualname, function, nodes in module.functions:
            returns = [r.value for r in nodes if isinstance(r, ast.Return) and r.value is not None]
            if len(returns) == 1:
                self.builders.setdefault(_owner_of(qualname), {})[function.name] = returns[0]
                self.arguments[returns[0]] = _parameters(nodes)
        self.owner = ""

    def text(self, node: ast.AST | None, local: dict, depth: int = 0) -> str:
        """The key *node* spells, with ``*`` for every part only the running program knows."""
        if node is None or depth > _MAX_DEPTH:
            return "*"
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bytes):
                return node.value.decode("utf-8", "replace")
            return node.value if isinstance(node.value, str) else "*"
        if isinstance(node, ast.JoinedStr):
            parts = [part.value if isinstance(part, ast.FormattedValue) else part for part in node.values]
            return "".join(self.text(part, local, depth + 1) for part in parts)
        if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
            known = [v for v in node.values[:-1] if not _is_unset_setting(v)]
            return self.text(known[0] if known else node.values[-1], local, depth + 1)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return self.text(node.left, local, depth + 1) + self.text(node.right, local, depth + 1)
        if isinstance(node, ast.Call):
            if _last_name(node.func) == "format" and isinstance(node.func, ast.Attribute):
                return re.sub(r"\{[^}]*\}", "*", self.text(node.func.value, local, depth + 1))
            if _receiver(node.func) in _ENV_READS and len(node.args) > 1:
                return self.text(node.args[1], local, depth + 1)
            built = _scoped(self.builders, node.func, self.owner)
            arguments = self.arguments.get(built, {}) if built else {}
            return self.text(built, {**local, **arguments}, depth + 1)
        bound = local.get(_last_name(node)) if isinstance(node, ast.Name) else None
        value = bound if bound is not None else _scoped(self.constants, node, self.owner)
        return self.text(value, local, depth + 1) if value is not None and value is not node else "*"


def _locals_of(nodes: list[ast.AST]) -> list[dict[str, ast.expr]]:
    """The local bindings, once more for every earlier value of a reused name, so none hides a family."""
    bound: dict[str, list[ast.expr]] = {}
    for target, value in _assignments(iter(nodes)):
        if isinstance(target, ast.Name):
            bound.setdefault(target.id, []).append(value)
    latest = {**_parameters(nodes), **{name: values[-1] for name, values in bound.items()}}
    return [latest] + [{**latest, name: value} for name, values in bound.items() for value in values[:-1]]


def _family(keys: _Keys, key: ast.expr | None, local: dict, path: str) -> str:
    family = re.sub(r"\*+", "*", "".join(keys.text(key, local).split()))
    readable = sum(c.isalnum() for c in family) >= _MIN_FAMILY_LETTERS and not family.startswith("*")
    return f"redis {family}" if readable else f"redis ?{path}"


def _redis_concepts(module: _Module, path: str) -> set[str]:
    names, keys = _redis_names(module), _Keys(module)
    found = set()
    top = [n for n in module.tree.body if not isinstance(n, (*_Functions, ast.ClassDef))]
    outside = [node for statement in top for node in module.walk(statement)]
    for qualname, nodes in [("", outside), *((name, nodes) for name, _, nodes in module.outermost)]:
        keys.owner = _owner_of(qualname)
        tables = _locals_of(nodes)
        for key in _redis_writes(nodes, names):
            found.update(_family(keys, key, local, path) for local in tables)
    return found


def _docstrings(nodes: list[ast.AST]) -> set[int]:
    """Ids of bare string statements: text about a table, not a statement that creates it."""
    return {id(n.value) for n in nodes if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)}


def _table_concepts(module: _Module, path: str) -> set[str]:
    if _MIGRATION_DIRS & set(path.split("/")[:-1]):
        return set()
    prose, names = _docstrings(module.nodes), set()
    for target, value in _assignments(iter(module.nodes)):
        if _last_name(target) == "__tablename__" and isinstance(value, ast.Constant):
            names.add(str(value.value))
    for node in module.nodes:
        if isinstance(node, ast.Call) and _last_name(node.func) == "Table" and len(node.args) >= 2:
            if isinstance(node.args[0], ast.Constant) and "metadata" in _receiver(node.args[1]):
                names.add(str(node.args[0].value))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in prose:
            names.update(_CREATE_TABLE.findall(node.value))
    return {f"table {name}" for name in names}


def persisted_in(source: str, path: str) -> set[str]:
    """Every concept the module at *path* with text *source* persists. Raises ``SyntaxError``.

    A module that spells none of the three kinds is not parsed, so its syntax is not checked here.
    """
    lower = source.lower()
    redis = ("redis" in lower or "pipe" in lower) and _REDIS_TEXT.search(source) is not None
    table = "__tablename__" in source or _TABLE_CALL_TEXT.search(source) is not None
    table = table or ("table" in lower and _CREATE_TEXT.search(source) is not None)
    process = _may_hold_state(source)
    if not (redis or table or process):
        return set()
    module = _Module(cast(ast.Module, parse_cache.parse(source)))
    found = _process_concepts(module, path) if process else set()
    if redis:
        found |= _redis_concepts(module, path)
    if table:
        found |= _table_concepts(module, path)
    return found
