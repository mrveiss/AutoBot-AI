# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Static analysis for #23531: does a test assert over the results of an unconfigured conftest MagicMock stub?

A hit needs ALL of: (1) a name resolving to a stand-in symbol (``testkit.stub_table.is_mock_symbol``); (2) that name
is CALLED (``X()``, ``X.m()``), directly or by a same-file helper it is passed to; (3) the call's result, or a value
derived from it (assignment, loop, comprehension, ``results.append(...)``), feeds an ``assert``; (4) the file never
configures it (``X.attr = ``, ``.return_value``/``.side_effect``, ``patch``/``patch.object``/``monkeypatch.setattr``
naming it or its module); (5) no earlier ``sys.modules`` pop/del/assignment of its module in the same file.
Importing the name, ``isinstance(x, X)``, annotations, and passing ``X`` as a collaborator are not hits.

Taint stops at a call whose func is not a source: ``svc = Service(Registry())`` makes ``svc`` real code's result and
``Registry`` a collaborator. Only pure builtins (``all``, ``len``, ``sorted``, ``getattr`` ...) pass taint through.
A comprehension or ``for`` over a tainted iterable taints its target (``for r in results``), so the iterable is
the carrier, not the loop body's calls.

Limits, by design: no inter-module data flow, no ``ex.submit(X)`` callbacks, a helper's taint is per parameter,
and only asserts inside a function are scanned (module- and class-scope asserts are not).

Displacement sighting (#23531 comment, not made worse here): a pop-and-reimport creates a SECOND copy of the
module; the restore fixture puts the original back in ``sys.modules`` but the parent package attribute keeps
pointing at the copy, so a string-form ``patch("agent_loop.think_tool.X")`` may hit a different object
(``tests/agents/test_causal_reasoning.py``). This analysis only reads source and the pre-test stub table, so it
neither creates nor hides that copy; the displacement rule below treats the pop as the file owning its module.
"""

from __future__ import annotations

import ast
import functools
from dataclasses import dataclass, field
from typing import Any

from testkit.stub_table import is_mock_symbol
from tools.lint import _parse_cache as parse_cache

Key = tuple[str, str]
Table = dict[str, dict[str, Any]]

_PATCH_LAST = frozenset({"patch", "setattr", "delattr", "setitem"})
_PATCH_SUFFIXES = ("patch.object", "patch.multiple", "patch.dict")
# Per API, the parameters that name what is replaced; every other argument is a replacement value or an option.
_TARGET_PARAMS = {"object": ("target", "attribute"), "setattr": ("target", "name"), "delattr": ("target", "name")}
_TARGET_PARAMS |= {"setitem": ("dic", "name"), "patch": ("target",), "multiple": ("target",)}
_MUTATORS = frozenset({"append", "add", "extend", "update", "put", "put_nowait", "insert", "appendleft", "setdefault"})
_FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)
_BLOCKS = (ast.stmt, ast.excepthandler, ast.match_case)
_SELF_NAMES = frozenset({"self", "cls"})
_PURE_BUILTINS = frozenset(
    {"all", "any", "len", "sum", "min", "max", "sorted", "list", "tuple", "set", "frozenset", "dict", "bool", "str"}
    | {"repr", "int", "float", "id", "type", "next", "iter", "reversed", "enumerate", "zip", "map", "filter"}
    | {"abs", "getattr"}
)


@functools.lru_cache(maxsize=None)
def _walk(node: ast.AST) -> tuple[ast.AST, ...]:
    """``ast.walk``, kept for the file being scanned (:func:`find_vacuous_usage` clears it): the taint passes
    revisit the same scopes once per stand-in symbol, and re-walking them was most of the guard's run time."""
    return tuple(ast.walk(node))


def _imports(tree: ast.AST) -> list[ast.Import | ast.ImportFrom]:
    """Every import statement. Imports are statements, so no expression is descended into."""
    found, pending = [], [tree]
    while pending:
        node = pending.pop(0)
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            found.append(node)
        else:
            pending += [c for c in ast.iter_child_nodes(node) if isinstance(c, _BLOCKS)]
    return found


def dotted(node: ast.AST | None) -> str | None:
    """``a.b.c`` for a Name/Attribute chain, else None."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    return ".".join([node.id, *reversed(parts)])


def _first_mock_key(parts: list[str], table: Table, imported: frozenset[str] = frozenset()) -> Key | None:
    """The first ``(module, symbol)`` along *parts* where module is a stand-in and symbol a mock.

    A dotted name the file's own ``import`` statements name (``from a.b.c import X``, ``import a.b.c``) is a MODULE
    the import system loaded from the stand-in's ``__path__``, never an attribute fetched through its catch-all."""
    for i in range(1, len(parts)):
        module = ".".join(parts[:i])
        if f"{module}.{parts[i]}" in imported:
            continue
        if module in table and f"{module}.{parts[i]}" not in table and is_mock_symbol(table, module, parts[i]):
            return module, parts[i]
    return None


def _imported_modules(tree: ast.AST) -> frozenset[str]:
    """Every dotted module path an ``import`` statement of the file loads, with all its package prefixes."""
    out: set[str] = set()
    for node in _imports(tree):
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = [node.module]
        else:
            continue
        for name in names:
            parts = name.split(".")
            out |= {".".join(parts[:i]) for i in range(1, len(parts) + 1)}
    return frozenset(out)


def _collect_aliases(tree: ast.AST) -> dict[str, list[tuple[str, int]]]:
    """``{name in code: [(dotted path it stands for, import line)]}``; ``import a.b.c`` binds ``a``."""
    out: dict[str, list[tuple[str, int]]] = {}
    for node in _imports(tree):
        if isinstance(node, ast.Import):
            pairs = [(a.asname, a.name) if a.asname else (a.name.partition(".")[0],) * 2 for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            pairs = [(a.asname or a.name, f"{node.module}.{a.name}") for a in node.names]
        else:
            continue
        for name, full in pairs:
            out.setdefault(name, []).append((full, node.lineno))
    return out


@dataclass
class _FileInfo:
    aliases: dict[str, list[tuple[str, int]]]
    table: Table
    imported: frozenset[str] = frozenset()
    cache: dict[str, list[tuple[Key, int]]] = field(default_factory=dict)

    def resolve(self, chain: str | None) -> list[tuple[Key, int]]:
        if chain is None:
            return []
        if chain not in self.cache:
            root, _, rest = chain.partition(".")
            found = []
            for full, line in self.aliases.get(root, ()):
                key = _first_mock_key((f"{full}.{rest}" if rest else full).split("."), self.table, self.imported)
                if key:
                    found.append((key, line))
            self.cache[chain] = found
        return self.cache[chain]

    def keys(self, chain: str | None) -> set[Key]:
        return {key for key, _ in self.resolve(chain)}


def _scan_keys(tree: ast.AST, info: _FileInfo) -> dict[Key, set[int]]:
    """Every stand-in symbol the file names, mapped to the lines of the imports that bind it."""
    lines: dict[Key, set[int]] = {}
    for node in _walk(tree):
        if isinstance(node, (ast.Name, ast.Attribute)):
            for key, line in info.resolve(dotted(node)):
                lines.setdefault(key, set()).add(line)
    return lines


# --- configuration: the file replaces or scripts the stand-in itself --------------------------------


def _is_patch_call(call: ast.Call) -> bool:
    name = dotted(call.func) or ""
    return name.rsplit(".", 1)[-1] in _PATCH_LAST or name.endswith(_PATCH_SUFFIXES)


def _patch_targets(call: ast.Call) -> list[ast.AST]:
    """The arguments naming what is replaced; a replacement VALUE that merely reads a mock exempts nothing.

    Roles come from the API called, never from an argument's type: a target path may be a variable or f-string."""
    last = (dotted(call.func) or "").rsplit(".", 1)[-1]
    kw = {k.arg: k.value for k in call.keywords if k.arg}
    if last == "dict":  # ``patch.dict(in_dict, values)``: the dict and the keys written into it
        values = [*call.args[1:2], kw.get("values")]
        keys = [k for v in values if isinstance(v, ast.Dict) for k in v.keys if k is not None]
        return [*call.args[:1], *([kw["in_dict"]] if "in_dict" in kw else []), *keys]
    names = _TARGET_PARAMS[last]
    positional = len(names)
    if last == "setattr" and len(call.args) == 2 and "value" not in kw:
        positional = 1  # ``setattr("dotted.path", value)``
    return [*call.args[:positional], *(kw[n] for n in names if n in kw)]


def _patched_keys(call: ast.Call, info: _FileInfo, keys: set[Key]) -> set[Key]:
    out: set[Key] = set()
    for arg in _patch_targets(call):
        out |= info.keys(dotted(arg))
        for sub in _walk(arg):
            if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                out |= {k for k in keys if sub.value == k[0] or sub.value.startswith(k[0] + ".")}
    return out


def _configured_keys(tree: ast.AST, info: _FileInfo, keys: set[Key]) -> set[Key]:
    out: set[Key] = set()
    for node in _walk(tree):
        if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Store):
            out |= info.keys(dotted(node))
        elif isinstance(node, ast.Call) and _is_patch_call(node):
            out |= _patched_keys(node, info, keys)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "configure_mock":
            out |= info.keys(dotted(node.func.value))  # reading ``.return_value`` configures nothing
    return out


# --- taint: does a source call's result reach an assert? --------------------------------------------


def _root_name(node: ast.AST) -> str | None:
    while isinstance(node, (ast.Attribute, ast.Subscript, ast.Starred)):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def _target_names(target: ast.AST | None) -> set[str]:
    if isinstance(target, (ast.Tuple, ast.List)):
        return set().union(*(_target_names(e) for e in target.elts)) if target.elts else set()
    name = _root_name(target) if target is not None else None
    return {name} if name else set()


def _flows(node: ast.AST) -> tuple[set[str], list[ast.AST]]:
    """``(names written, expressions they take their value from)`` for one node."""
    if isinstance(node, ast.Assign):
        return set().union(*(_target_names(t) for t in node.targets)), [node.value]
    if isinstance(node, (ast.AnnAssign, ast.AugAssign, ast.NamedExpr)) and node.value is not None:
        return _target_names(node.target), [node.value]
    if isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
        return _target_names(node.target), [node.iter]
    if isinstance(node, ast.withitem):
        return _target_names(node.optional_vars), [node.context_expr]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _MUTATORS:
        return _target_names(node.func.value), [*node.args, *(k.value for k in node.keywords)]
    return set(), []


def _tainted(expr: ast.AST, names: set[str], is_source) -> bool:
    """Does *expr* carry a source call's result? A real call's arguments are collaborators, not carriers."""
    if isinstance(expr, ast.Call):
        if is_source(expr):
            return True
        passes = isinstance(expr.func, ast.Name) and expr.func.id in _PURE_BUILTINS
        parts = [expr.func, *expr.args, *(k.value for k in expr.keywords)] if passes else [expr.func]
        return any(_tainted(p, names, is_source) for p in parts)
    if isinstance(expr, ast.Name):
        return expr.id in names
    return any(_tainted(c, names, is_source) for c in ast.iter_child_nodes(expr))


def _propagate(scope: ast.AST, is_source) -> set[str]:
    names: set[str] = set()
    for _ in range(10):
        before = len(names)
        for node in _walk(scope):
            written, values = _flows(node)
            if written and any(_tainted(v, names, is_source) for v in values):
                names |= written
        if len(names) == before:
            break
    return names


def _is_assert_call(node: ast.AST) -> bool:
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
        return False
    attr = node.func.attr
    return attr.startswith("assert") and not attr.startswith("assert_")


def _can_feed(scope: ast.AST, is_source) -> bool:
    """Both ends must exist: without an assert, or without a source call to seed the taint, nothing can reach one."""
    nodes = _walk(scope)
    if not any(isinstance(n, ast.Assert) or _is_assert_call(n) for n in nodes):
        return False
    return any(isinstance(n, ast.Call) and is_source(n) for n in nodes)


def _fed_assert_line(scope: ast.AST, is_source) -> int | None:
    """Line of the first assert in *scope* fed by a source call, or None."""
    if not _can_feed(scope, is_source):
        return None
    names = _propagate(scope, is_source)
    for node in _walk(scope):
        if isinstance(node, ast.Assert) and _tainted(node.test, names, is_source):
            return node.lineno
        if _is_assert_call(node) and any(_tainted(a, names, is_source) for a in node.args):
            return node.lineno
    return None


# --- same-file helpers: ``self._race(X, ...)`` asserts over the calls it makes to its parameter ---------


def _params(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    return [a.arg for a in [*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs]]


def _asserting_params(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Parameters of *fn* that it calls and whose results feed one of its own asserts."""
    out = set()
    for param in _params(fn):
        if param not in _SELF_NAMES and _fed_assert_line(fn, _calls_name(param)) is not None:
            out.add(param)
    return out


def _calls_name(name: str):
    return lambda n: isinstance(n.func, ast.Name) and n.func.id == name


def _helpers(tree: ast.AST) -> dict[str, tuple[list[str], set[str]]]:
    found = {}
    for node in _walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            asserting = _asserting_params(node)
            if asserting:
                found[node.name] = (_params(node), asserting)
    return found


def _helper_hits(call: ast.Call, helpers: dict, info: _FileInfo) -> set[Key]:
    """Stand-in symbols passed to a helper parameter that the helper calls and asserts over."""
    name = call.func.id if isinstance(call.func, ast.Name) else getattr(call.func, "attr", None)
    if name not in helpers:
        return set()
    params, asserting = helpers[name]
    if isinstance(call.func, ast.Attribute) and params and params[0] in _SELF_NAMES:
        params = params[1:]
    bound = list(zip(params, call.args)) + [(k.arg, k.value) for k in call.keywords]
    out: set[Key] = set()
    for param, arg in bound:
        if param in asserting:
            out |= info.keys(dotted(arg))
    return out


# --- entry point --------------------------------------------------------------------------------------


def _is_sys_modules(node: ast.AST) -> bool:
    return dotted(node) == "sys.modules"


def _string_literals(node: ast.AST) -> set[str]:
    return {n.value for n in _walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)}


def _name_literals(tree: ast.AST) -> dict[str, set[str]]:
    """``{variable: strings in the tuple/list literal assigned to it}``."""
    found: dict[str, set[str]] = {}
    for node in _walk(tree):
        value = getattr(node, "value", None)
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(value, (ast.Tuple, ast.List)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    found.setdefault(target.id, set()).update(_string_literals(value))
    for _ in range(3):  # a few passes: ``for n in _NAMES`` and ``_D = {k: 1 for k in _NAMES}`` chain
        for node in _walk(tree):
            _extend_from_iteration(node, found)
    return found


def _iter_names(it: ast.AST, found: dict[str, set[str]]) -> set[str]:
    """Strings an iterable expression stands for: its literals plus those of every variable it names."""
    names = set(_string_literals(it))
    for sub in _walk(it):
        if isinstance(sub, ast.Name):
            names |= found.get(sub.id, set())
    return names


def _extend_from_iteration(node: ast.AST, found: dict[str, set[str]]) -> None:
    """``for n in X`` binds ``n`` to X's strings; ``_D = {n: .. for n in X}`` makes ``_D`` carry them too."""
    if isinstance(node, (ast.For, ast.AsyncFor)) and isinstance(node.target, ast.Name):
        found.setdefault(node.target.id, set()).update(_iter_names(node.iter, found))
    elif isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(
        node.value, (ast.DictComp, ast.ListComp, ast.SetComp)
    ):
        names = set().union(*(_iter_names(g.iter, found) for g in node.value.generators))
        for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
            if isinstance(target, ast.Name):
                found.setdefault(target.id, set()).update(names)


def _named_modules(arg: ast.AST, literals: dict[str, set[str]]) -> set[str]:
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return {arg.value}
    return literals.get(arg.id, set()) if isinstance(arg, ast.Name) else set()


def _displacements(tree: ast.AST) -> list[tuple[int, set[str]]]:
    """``(line, modules)`` for ``sys.modules.pop(x)``, ``del sys.modules[x]`` and ``sys.modules[x] = ...``."""
    literals = _name_literals(tree)
    found = []
    for node in _walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args:
            if node.func.attr == "pop" and _is_sys_modules(node.func.value):
                found.append((node.lineno, _named_modules(node.args[0], literals)))
        elif isinstance(node, (ast.Delete, ast.Assign)):
            for t in node.targets:
                if isinstance(t, ast.Subscript) and _is_sys_modules(t.value):
                    found.append((node.lineno, _named_modules(t.slice, literals)))
    return found


def _touches_table(aliases: dict[str, list[tuple[str, int]]], table: Table) -> bool:
    for pairs in aliases.values():
        for full, _ in pairs:
            parts = full.split(".")
            if any(".".join(parts[:i]) in table for i in range(1, len(parts) + 1)):
                return True
            if any(name.startswith(full + ".") for name in table):  # ``import pkg.sub`` binds ``pkg``
                return True
    return False


def _direct_hits(tree: ast.AST, info: _FileInfo, live: set[Key]) -> set[tuple[Key, int]]:
    funcs = [n for n in _walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    hits: set[tuple[Key, int]] = set()
    for key in live:

        def is_source(n: ast.Call, key=key) -> bool:
            return key in info.keys(dotted(n.func)) and not _is_mock_assertion(n)

        for fn in funcs:
            line = _fed_assert_line(fn, is_source)
            if line is not None:
                hits.add((key, line))
    return hits


def _is_mock_assertion(call: ast.Call) -> bool:
    return isinstance(call.func, ast.Attribute) and call.func.attr.startswith("assert_")


def stub_symbols_named(source: str, table: Table) -> set[Key]:
    """Stand-in ``(module, symbol)`` pairs *source* imports and names, by the scanner's own resolve path."""
    _walk.cache_clear()
    tree = parse_cache.parse(source)
    aliases = _collect_aliases(tree)
    if not _touches_table(aliases, table):
        return set()
    return set(_scan_keys(tree, _FileInfo(aliases, table, _imported_modules(tree))))


def _in_scope(import_line: int, use_line: int, ranges: list[tuple[int, int]]) -> bool:
    """The import is at module level, or inside a function that also encloses the use."""
    inner = [r for r in ranges if r[0] <= import_line <= r[1]]
    return not inner or any(r[0] <= use_line <= r[1] for r in inner)


def _is_displaced(key: Key, use_line: int, import_lines: set[int], displaced, ranges) -> bool:
    """A pop of the module precedes the import binding the name at *use_line*: the latest import before it that is
    visible from there (module level, or in a function enclosing the use; another function's import does not count)."""
    visible = {ln for ln in import_lines if _in_scope(ln, use_line, ranges)} or import_lines
    before = [ln for ln in visible if ln <= use_line]
    binding = max(before) if before else min(visible)
    return any(d < binding and key[0] in mods for d, mods in displaced)


def find_vacuous_usage(source: str, table: Table) -> list[tuple[int, str, str]]:
    """``(line, module, symbol)`` per stand-in symbol whose results *source* asserts over; see module docstring."""
    _walk.cache_clear()  # never hold more than one file's trees
    tree = parse_cache.parse(source)
    aliases = _collect_aliases(tree)
    if not _touches_table(aliases, table):
        return []
    info = _FileInfo(aliases, table, _imported_modules(tree))
    import_lines = _scan_keys(tree, info)
    live = set(import_lines) - _configured_keys(tree, info, set(import_lines))
    if not live:  # every hit is a live symbol
        return []
    helpers = _helpers(tree)
    hits = _direct_hits(tree, info, live)
    for node in _walk(tree):
        if isinstance(node, ast.Call):
            hits |= {(key, node.lineno) for key in _helper_hits(node, helpers, info) & live}
    if not hits:  # displacement only ever removes a hit
        return []
    displaced = _displacements(tree)
    ranges = [(n.lineno, n.end_lineno or n.lineno) for n in _walk(tree) if isinstance(n, _FUNCS)]
    return sorted(
        (line, key[0], key[1])
        for key, line in hits
        if not _is_displaced(key, line, import_lines[key], displaced, ranges)
    )
