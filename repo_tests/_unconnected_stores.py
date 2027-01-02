# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Queues and stores that are written and never read (#20512).

Two shapes, both of which the #20234 instance (``file_cleanup_queue``: rows scheduled for
deletion, nothing ever claims them) exemplifies:

* **SQL tables**: ``CREATE TABLE <name>`` in a tracked ``.sql`` or production ``.py`` file whose
  name no production code reads or writes. A consumer is a ``FROM``/``JOIN``/``INTO``/``UPDATE``
  clause naming the table in production code that is not DDL: not a ``.sql`` file, not under
  ``migrations/`` or ``schemas/``. A trigger inside the schema that inserts rows is DDL, which is
  how ``file_cleanup_queue`` is filled yet unread.
* **Redis lists and streams**: a key pushed with ``lpush``/``rpush``/``xadd`` for which no
  ``lrange``/``lpop``/``rpop``/``blpop``/``brpop``/``lmove``/``lindex``/``xread``/
  ``xreadgroup``/``xrange``/``xrevrange`` call names the same key anywhere in production code.
  A key is the string literal passed, the literal prefix of an f-string (before the first
  ``{``), or the value of a ``NAME = "..."`` constant the argument names.
  A read inside a Lua script counts through its helper: where a function runs ``.eval(`` on a script
  of the same file that makes one of these reads (``redis.call('LMOVE', ...)``), the first argument
  of each call to that function, by its bare name or on ``self``/``cls``, is a key that is read.
  A push inside a Lua script counts too: ``redis.call('LPUSH', KEYS[n], ...)`` pushes to what the file's ``.eval(``
  of that script passes at ``KEYS[n]``, a literal or a constant of the file. A key the same file's scripts also take
  entries off (``redis.call('LREM', KEYS[n], ...)``) is not judged by this: its consumer holds the entry it removes.

WHAT THIS CANNOT SEE
--------------------
* **A key built at runtime** (a local variable, a function result, concatenation): it resolves to
  nothing and is not reported. ``unresolved_keys`` counts them so the blind share is a number.
* **Redis types other than list/stream**: sets, sorted sets, hashes and plain keys are not
  queues in this sense and are out of scope; so is pub/sub (a publish with no subscriber is not
  stored).
* **A consumer by key prefix scan** (``scan_iter("history:*")`` then read): the key is read, but
  not by a call naming it, so it is reported. It belongs in the baseline or gains a named read.
* **Other reads through a script**: a script kept in a ``.lua`` file or another module, a helper that
  is called from another module, and a key passed straight to ``.eval(``. Which of its keys a script
  reads is not looked at either: the helper's first argument is taken for it.
* **ORM-mapped tables** (``__tablename__ =`` or ``Table("name"``) are counted as read: the model's
  users are the module detector's business. Tables created by Ansible/SQL outside the
  tracked ``.sql``/``.py`` set.
* **A consumer that is dead**: a read inside a function nothing calls counts as a read.
* Two producers sharing one key name are one key; a consumer of either connects both.
"""

from __future__ import annotations

import ast
import re

from repo_tests._unconnected_common import Tree, is_production

from tools.lint._parse_cache import parse

_TABLE_RE = re.compile(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[\"`]?(\w+)[\"`]?\s*\(", re.IGNORECASE)
_ORM_RE = re.compile(r"(?:__tablename__\s*=|\bTable\(\s*)\s*[\"'](\w+)[\"']")
#: Tables a framework reads on its own; no application code names them.
_FRAMEWORK_TABLES = frozenset({"alembic_version"})
_DDL_DIRS = ("migrations", "schemas")
#: Trees whose queues and tables are judged. Readers are looked for in every production file.
STORE_ROOTS = ("autobot-backend", "autobot-slm-backend", "autobot_shared", "autobot-infrastructure")
_STORE_PREFIXES = tuple(f"{r}/" for r in STORE_ROOTS)
#: A file that can hold a query at all; the clause scan is the costly one, so it runs only on these.
_SQL_WORDS = ("SELECT", "INSERT", "UPDATE", "DELETE", "select ", "insert into")

_PUSH = r"lpush|rpush|xadd"
_READ = r"lrange|lpop|rpop|blpop|brpop|lmove|blmove|brpoplpush|lindex|xread|xreadgroup|xrange|xrevrange"
_CALL = r"\.(?:{ops})\(\s*(?P<arg>f?[\"'][^\"'\n]*[\"']|[\w.]+)"
_PUSH_RE = re.compile(_CALL.format(ops=_PUSH))
_READ_RE = re.compile(_CALL.format(ops=_READ))
#: Pushes and removals as a Lua script makes them on a key it was given, with the key's position.
_LUA_PUSH_RE = re.compile(rf"redis\.p?call\(\s*[\"'](?:{_PUSH})[\"']\s*,\s*KEYS\[(\d+)\]", re.IGNORECASE)
_LUA_TAKE_RE = re.compile(r"redis\.p?call\(\s*[\"']lrem[\"']\s*,\s*KEYS\[(\d+)\]", re.IGNORECASE)
#: The same reads as a Lua script makes them.
_LUA_READ_RE = re.compile(rf"redis\.p?call\(\s*[\"'](?:{_READ})[\"']", re.IGNORECASE)
_CONST_RE = re.compile(r"^[ \t]*(\w+)\s*(?::[^=\n]+)?=\s*f?[\"']([^\"'\n]+)[\"']", re.MULTILINE)
_QUEUE_OPS = (".lpush(", ".rpush(", ".xadd(")
_SQL_SUFFIXES = (".py", ".sh", ".j2")


def _is_ddl_file(rel: str) -> bool:
    return rel.endswith(".sql") or any(d in rel.split("/")[:-1] for d in _DDL_DIRS)


def tables(tree: Tree) -> dict[str, str]:
    """``{table name: defining file}`` for every ``CREATE TABLE`` in a tracked ``.sql`` or production ``.py`` file."""
    found: dict[str, str] = {}
    for rel in tree.select(".sql", ".py", production=False):
        if not rel.startswith(_STORE_PREFIXES) or (rel.endswith(".py") and not is_production(rel)):
            continue
        text = tree.text(rel)
        if "CREATE" in text or "create table" in text:
            for name in _TABLE_RE.findall(text):
                found.setdefault(name.lower(), rel)
    return found


def unread_tables(tree: Tree) -> list[str]:
    """Defined table names that no production non-DDL file reads, writes or maps to an ORM model."""
    defined = tables(tree)
    if not defined:
        return []
    clause = re.compile(
        r"\b(?:FROM|JOIN|INTO|UPDATE)\s+[\"`]?(%s)\b" % "|".join(map(re.escape, sorted(defined))), re.IGNORECASE
    )
    used: set[str] = set()
    for rel in tree.select(*_SQL_SUFFIXES):
        text = tree.text(rel)
        if _is_ddl_file(rel):
            continue
        if "__tablename__" in text or "Table(" in text:
            used.update(m.lower() for m in _ORM_RE.findall(text))
        if any(word in text for word in _SQL_WORDS):
            used.update(m.lower() for m in clause.findall(text))
    return sorted(name for name in defined if name not in used and name not in _FRAMEWORK_TABLES)


def _key(arg: str, constants: dict[str, str]) -> str | None:
    if arg[0] in "\"'" or arg[:2] in ('f"', "f'"):
        return arg.lstrip("f")[1:-1].split("{")[0] or None
    return (constants.get(arg.rsplit(".", 1)[-1]) or "").split("{")[0] or None


def _file_constants(tree: Tree, rel: str, cache: dict[str, dict[str, str]]) -> dict[str, str]:
    """The ``NAME = "..."`` constants of one file, read once and only when one of its calls needs them."""
    if rel not in cache:
        cache[rel] = dict(_CONST_RE.findall(tree.text(rel)))
    return cache[rel]


def _runs_a_reading_script(function: ast.AST, scripts: set[str]) -> bool:
    """Whether *function* passes one of *scripts* (names), or the text of such a script, to ``.eval(``."""
    for call in ast.walk(function):
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == "eval":
            script = call.args[0] if call.args else None
            if (isinstance(script, ast.Name) and script.id in scripts) or (
                isinstance(script, ast.Constant) and _LUA_READ_RE.search(str(script.value))
            ):
                return True
    return False


def _called_here(call: ast.Call) -> str | None:
    """The name of a function that *call* finds in its own file: bare, or on ``self``/``cls``."""
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr if isinstance(func.value, ast.Name) and func.value.id in ("self", "cls") else None
    return func.id if isinstance(func, ast.Name) else None


def _keys_read_by_script(source: str, constants: dict[str, str]) -> set[str]:
    """The keys handed as first argument to a helper of the same file that runs a reading Lua script."""
    nodes = list(ast.walk(parse(source)))
    scripts = {
        target.id
        for node in nodes
        if isinstance(node, ast.Assign) and _LUA_READ_RE.search(ast.get_source_segment(source, node.value) or "")
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    functions = [node for node in nodes if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
    helpers = {function.name for function in functions if _runs_a_reading_script(function, scripts)}
    given = [n.args[0] for n in nodes if isinstance(n, ast.Call) and n.args and _called_here(n) in helpers]
    plain = [a for a in given if isinstance(a, (ast.Constant, ast.JoinedStr, ast.Name, ast.Attribute))]
    return {key for a in plain if (key := _key(ast.unparse(a), constants))}


def _keys_given_to_scripts(source: str, constants: dict[str, str], operation: re.Pattern[str]) -> set[str]:
    """The keys passed to ``.eval(`` at the ``KEYS[n]`` positions where the script of that call does *operation*."""
    nodes = list(ast.walk(parse(source)))
    positions = {
        target.id: {int(n) for n in operation.findall(ast.get_source_segment(source, node.value) or "")}
        for node in nodes
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    keys: set[str] = set()
    for call in nodes:
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == "eval"):
            continue
        if not (call.args and isinstance(call.args[0], ast.Name)):
            continue
        for position in positions.get(call.args[0].id, ()):
            given = call.args[: position + 2]  # the script, the number of keys, KEYS[1] up to KEYS[position]
            if len(given) < position + 2 or any(isinstance(argument, ast.Starred) for argument in given):
                continue
            if isinstance(given[-1], (ast.Constant, ast.Name, ast.Attribute)):
                key = _key(ast.unparse(given[-1]), constants)
                keys.update([key] if key else [])
    return keys


def queue_keys(tree: Tree) -> tuple[dict[str, str], set[str], int]:
    """``({pushed key: first producing file}, read keys, producer calls whose key is not resolvable)``.

    A constant is resolved from the file that makes the call. A key held in another module's
    constant (or any variable) is unresolvable, and counted in the third value.
    """
    cache: dict[str, dict[str, str]] = {}
    pushed: dict[str, str] = {}
    read: set[str] = set()
    unresolved = 0
    for rel in tree.select(".py"):
        text = tree.text(rel)
        if _LUA_READ_RE.search(text):
            read |= _keys_read_by_script(text, _file_constants(tree, rel, cache))
        if rel.startswith(_STORE_PREFIXES) and _LUA_PUSH_RE.search(text):
            constants = _file_constants(tree, rel, cache)
            taken = _keys_given_to_scripts(text, constants, _LUA_TAKE_RE)
            for key in sorted(_keys_given_to_scripts(text, constants, _LUA_PUSH_RE) - taken):
                pushed.setdefault(key, rel)
        judged = rel.startswith(_STORE_PREFIXES) and any(op in text for op in _QUEUE_OPS)
        pushes = _PUSH_RE.finditer(text) if judged else ()
        for kind, matches in ((True, pushes), (False, _READ_RE.finditer(text))):
            for m in matches:
                arg = m.group("arg")
                quoted = arg[0] in "\"'" or arg[:2] in ('f"', "f'")
                key = _key(arg, {} if quoted else _file_constants(tree, rel, cache))
                if key is None:
                    unresolved += kind
                elif kind:
                    pushed.setdefault(key, rel)
                else:
                    read.add(key)
    return pushed, read, unresolved


def unread_queues(tree: Tree) -> list[str]:
    """Keys pushed in production code whose key no read call names, as ``"<file>:<key>"``."""
    pushed, read, _ = queue_keys(tree)
    return sorted(f"{rel}:{key}" for key, rel in pushed.items() if key not in read)


def store_files(tree: Tree) -> list[str]:
    """The files this detector judges: those pushing to a queue and those defining a table."""
    pushing = [
        rel
        for rel in tree.select(".py", under=STORE_ROOTS)
        if any(op in tree.text(rel) for op in _QUEUE_OPS) or _LUA_PUSH_RE.search(tree.text(rel))
    ]
    return sorted({*pushing, *tables(tree).values()})
