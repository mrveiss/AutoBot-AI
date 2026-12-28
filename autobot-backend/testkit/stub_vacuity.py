# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Static analysis for #23531: does a test assert over the results of an unconfigured conftest MagicMock stub?

A hit needs ALL of: (1) a name resolving to a stand-in symbol (``testkit.stub_table.is_mock_symbol``); (2) that name
is CALLED (``X()``, ``X.m()``), directly or by a same-file helper it is passed to; (3) the call's result, or a value
derived from it (assignment, loop, comprehension, ``results.append(...)``), feeds an ``assert``; (4) no
configuration of it (``X.attr = ``, ``.return_value``/``.side_effect``, ``patch``/``patch.object``/
``monkeypatch.setattr`` naming it or its module) applies to the test that asserts: one in the test or a helper it
reaches, on its decorators or its class's, in a fixture it requests (autouse included), in the class or module setup
pytest runs for it, or at module or class level. Every test that reaches the assert needs one; another test's
configuration does not count; (5) no ``sys.modules`` pop/del/assignment of its module that has run before the import
binding the name (:mod:`testkit.stub_vacuity_scope`, which also scopes names and same-file helpers).
Importing the name, ``isinstance(x, X)``, annotations, and passing ``X`` as a collaborator are not hits.

Taint stops at a call whose func is not a source: ``svc = Service(Registry())`` makes ``svc`` real code's result and
``Registry`` a collaborator. Only pure builtins (``all``, ``len``, ``sorted``, ``getattr`` ...) pass taint through.
A comprehension or ``for`` over a tainted iterable taints its target (``for r in results``), so the iterable is
the carrier, not the loop body's calls.

Limits, by design: no inter-module data flow, no ``ex.submit(X)`` callbacks, a helper's taint is per parameter,
and only asserts inside a function are scanned (module- and class-scope asserts are not).

Accepted limits (#23683). These can let a vacuous assert pass:

- order and extent are not judged: a configuration after the assert, in a closed ``with`` block or in fixture
  teardown still exempts the test;
- conditional execution is not judged: a configuration or ``sys.modules`` pop under a branch that never runs counts,
  and so does a module-level patcher object that is never started;
- a class decorator exempts the whole class, including methods it does not wrap (helpers, subclass overrides);
- an outer class's autouse fixture counts for a nested class that overrides it;
- a pop is credited to the class holding the import, whoever calls it: a module-level test calling a method of
  that class reaches the import with no pop, and the hit is still dropped;
- a setup hook of a class the runner does not collect counts when no collected class runs that code;
- a ``self.`` call resolves to the base class's helper when the base defines one, so an assert in the collected
  subclass's override is not checked.

These can flag a test that is in fact configured, or one that uses no stub:

- a fixture from a directory ``conftest.py``, requested by its ``name=`` alias or fetched with
  ``request.getfixturevalue`` is not seen;
- a function reached without a direct call (callback, thread target, ``ex.submit``) is not followed;
- a unittest base is known by a name ending ``TestCase``, so ``setUp`` on a class whose imported base is named
  otherwise does not count;
- for an import in a module helper, the fixture requests read are the helper's, not the calling test's;
- a lambda parameter does not shadow a stubbed import of the same name.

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
from testkit.stub_vacuity_scope import Scopes, target_names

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
    scopes: Scopes
    imported: frozenset[str] = frozenset()
    cache: dict[tuple[str, int], list[tuple[Key, int]]] = field(default_factory=dict)

    def resolve(self, chain: str | None, line: int) -> list[tuple[Key, int]]:
        """``(stand-in symbol, import line)`` for *chain* as written at *line*."""
        if chain is None or chain.partition(".")[0] not in self.aliases:
            return []
        if (chain, line) not in self.cache:
            root, _, rest = chain.partition(".")
            found = []
            for full, at in self.scopes.bindings(root, line, self.aliases[root]):
                key = _first_mock_key((f"{full}.{rest}" if rest else full).split("."), self.table, self.imported)
                if key:
                    found.append((key, at))
            self.cache[chain, line] = found
        return self.cache[chain, line]

    def symbols(self, chain: str | None, line: int) -> set[Key]:
        return {key for key, _ in self.resolve(chain, line)}


def _file_info(tree: ast.AST, aliases: dict[str, list[tuple[str, int]]], table: Table) -> _FileInfo:
    return _FileInfo(aliases, table, Scopes(_walk(tree)), _imported_modules(tree))


def _scan_keys(tree: ast.AST, info: _FileInfo) -> set[Key]:
    """Every stand-in symbol the file names."""
    found: set[Key] = set()
    for node in _walk(tree):
        if isinstance(node, (ast.Name, ast.Attribute)):
            found |= info.symbols(dotted(node), node.lineno)
    return found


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
        out |= info.symbols(dotted(arg), call.lineno)
        for sub in _walk(arg):
            if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                out |= {k for k in keys if sub.value == k[0] or sub.value.startswith(k[0] + ".")}
    return out


def _configured_by(node: ast.AST, info: _FileInfo, keys: set[Key]) -> set[Key]:
    """The symbols *node* replaces or scripts."""
    if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Store):
        return info.symbols(dotted(node), node.lineno)
    if not isinstance(node, ast.Call):
        return set()
    if _is_patch_call(node):
        return _patched_keys(node, info, keys)
    if isinstance(node.func, ast.Attribute) and node.func.attr == "configure_mock":
        return info.symbols(dotted(node.func.value), node.lineno)  # reading ``.return_value`` configures nothing
    return set()


def _configuration_sites(tree: ast.AST, info: _FileInfo, keys: set[Key]) -> dict[Key, set[int]]:
    """``{symbol: lines that configure it}``."""
    sites: dict[Key, set[int]] = {}
    for node in _walk(tree):
        for key in _configured_by(node, info, keys):
            sites.setdefault(key, set()).add(node.lineno)
    return sites


# --- taint: does a source call's result reach an assert? --------------------------------------------


def _flows(node: ast.AST) -> tuple[set[str], list[ast.AST]]:
    """``(names written, expressions they take their value from)`` for one node."""
    if isinstance(node, ast.Assign):
        return set().union(*(target_names(t) for t in node.targets)), [node.value]
    if isinstance(node, (ast.AnnAssign, ast.AugAssign, ast.NamedExpr)) and node.value is not None:
        return target_names(node.target), [node.value]
    if isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
        return target_names(node.target), [node.iter]
    if isinstance(node, ast.withitem):
        return target_names(node.optional_vars), [node.context_expr]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _MUTATORS:
        return target_names(node.func.value), [*node.args, *(k.value for k in node.keywords)]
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
    while True:  # to a fixed point: ``names`` only grows, so the break is reached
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


def _helper_hits(call: ast.Call, info: _FileInfo, asserting_of) -> set[tuple[Key, int]]:
    """``(symbol, import line)`` passed to a helper parameter that the helper calls and asserts over."""
    out: set[tuple[Key, int]] = set()
    for helper in info.scopes.helpers_for(call):
        asserting = asserting_of(helper)
        if not asserting:
            continue
        params = _params(helper)
        if isinstance(call.func, ast.Attribute) and params and params[0] in _SELF_NAMES:
            params = params[1:]
        for param, arg in [*zip(params, call.args), *((k.arg, k.value) for k in call.keywords)]:
            if param in asserting:
                out |= set(info.resolve(dotted(arg), call.lineno))
    return out


# --- entry point --------------------------------------------------------------------------------------


def _is_sys_modules(node: ast.AST) -> bool:
    return dotted(node) == "sys.modules"


def _string_literals(node: ast.AST) -> set[str]:
    return {n.value for n in _walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)}


def _name_bindings(tree: ast.AST) -> dict[str, list[tuple[int, list[ast.expr]]]]:
    """``{variable: [(binding line, expressions whose strings it takes)]}`` for a tuple/list literal or comprehension
    assigned to it, and for a ``for`` over an iterable."""
    found: dict[str, list[tuple[int, list[ast.expr]]]] = {}
    for node in _walk(tree):
        if isinstance(node, (ast.For, ast.AsyncFor)):
            targets, values = [node.target], [node.iter]
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if isinstance(node.value, (ast.Tuple, ast.List)):
                values = [node.value]
            elif isinstance(node.value, (ast.DictComp, ast.ListComp, ast.SetComp)):
                values = [g.iter for g in node.value.generators]
            else:
                continue
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                found.setdefault(target.id, []).append((node.lineno, values))
    return found


def _strings(expr: ast.expr, scopes: Scopes, bound, seen: frozenset = frozenset()) -> set[str]:
    """Strings *expr* stands for: its literals plus those of each variable it names, in the scope naming it."""
    out = _string_literals(expr)
    for sub in _walk(expr):
        if isinstance(sub, ast.Name):
            values = bound.get(sub.id, [])
            visible = {at for _, at in scopes.visible(sub.id, sub.lineno, [at for at, _ in values])}
            for at, exprs in values:
                if at in visible and (sub.id, at) not in seen:
                    for value in exprs:
                        out |= _strings(value, scopes, bound, seen | {(sub.id, at)})
    return out


def _named_modules(arg: ast.AST, scopes: Scopes, bound) -> set[str]:
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return {arg.value}
    if not isinstance(arg, ast.Name):
        return set()
    if arg not in scopes.inner:
        return _strings(arg, scopes, bound)
    return set() if scopes.inner[arg] is None else _strings(scopes.inner[arg], scopes, bound)


def _displacements(tree: ast.AST, scopes: Scopes) -> list[tuple[int, set[str]]]:
    """``(line, modules)`` for ``sys.modules.pop(x)``, ``del sys.modules[x]`` and ``sys.modules[x] = ...``."""
    bound = _name_bindings(tree)
    found = []
    for node in _walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args:
            if node.func.attr == "pop" and _is_sys_modules(node.func.value):
                found.append((node.lineno, _named_modules(node.args[0], scopes, bound)))
        elif isinstance(node, (ast.Delete, ast.Assign)):
            for t in node.targets:
                if isinstance(t, ast.Subscript) and _is_sys_modules(t.value):
                    found.append((node.lineno, _named_modules(t.slice, scopes, bound)))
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


def _direct_hits(tree: ast.AST, info: _FileInfo, keys: set[Key]) -> set[tuple[Key, int, int]]:
    """``(symbol, assert line, import line)``; each local binding of a symbol is followed on its own."""
    funcs = [n for n in _walk(tree) if isinstance(n, _FUNCS)]
    bound: set[tuple[Key, int]] = set()
    for node in _walk(tree):
        if isinstance(node, ast.Call):
            bound |= {pair for pair in info.resolve(dotted(node.func), node.lineno) if pair[0] in keys}
    hits: set[tuple[Key, int, int]] = set()
    for pair in bound:

        def is_source(n: ast.Call, pair=pair) -> bool:
            return pair in info.resolve(dotted(n.func), n.lineno) and not _is_mock_assertion(n)

        for fn in funcs:
            line = _fed_assert_line(fn, is_source)
            if line is not None:
                hits.add((pair[0], line, pair[1]))
    return hits


def _is_mock_assertion(call: ast.Call) -> bool:
    return isinstance(call.func, ast.Attribute) and call.func.attr.startswith("assert_")


def _all_hits(tree: ast.AST, info: _FileInfo, keys: set[Key]) -> set[tuple[Key, int, int]]:
    """:func:`_direct_hits` plus the calls that hand a symbol to an asserting same-file helper."""
    hits = _direct_hits(tree, info, keys)
    asserting_of = functools.lru_cache(maxsize=None)(_asserting_params)
    for node in _walk(tree):
        if isinstance(node, ast.Call):
            passed = _helper_hits(node, info, asserting_of)
            hits |= {(key, node.lineno, at) for key, at in passed if key in keys}
    return hits


def stub_symbols_named(source: str, table: Table) -> set[Key]:
    """Stand-in ``(module, symbol)`` pairs *source* imports and names, by the scanner's own resolve path."""
    _walk.cache_clear()
    tree = ast.parse(source)
    aliases = _collect_aliases(tree)
    if not _touches_table(aliases, table):
        return set()
    return _scan_keys(tree, _file_info(tree, aliases, table))


def _is_displaced(module: str, import_line: int, displaced, scopes: Scopes) -> bool:
    """A pop of the module has run by the time the import that binds the name does."""
    sites = [site for site, mods in displaced if module in mods]
    return bool(sites) and scopes.displaced(sites, import_line)


def find_vacuous_usage(source: str, table: Table) -> list[tuple[int, str, str]]:
    """``(line, module, symbol)`` per stand-in symbol whose results *source* asserts over; see module docstring."""
    _walk.cache_clear()  # never hold more than one file's trees
    tree = ast.parse(source)
    aliases = _collect_aliases(tree)
    if not _touches_table(aliases, table):
        return []
    info = _file_info(tree, aliases, table)
    named = _scan_keys(tree, info)
    hits = _all_hits(tree, info, named) if named else set()
    if not hits:  # configuration and displacement only ever remove a hit
        return []
    sites = _configuration_sites(tree, info, named)
    hits = {hit for hit in hits if not info.scopes.configured(sites.get(hit[0], set()), hit[1])}
    if not hits:
        return []
    displaced = _displacements(tree, info.scopes)
    return sorted(
        {(line, key[0], key[1]) for key, line, at in hits if not _is_displaced(key[0], at, displaced, info.scopes)}
    )
