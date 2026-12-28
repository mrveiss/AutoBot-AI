# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Whether a scope holding a firewall verdict can keep the original after QUARANTINE (#23706).

Used by ``firewall_verdict_consumers_17820_test.py``. The original is what the scope inspected, or passed to
``apply_verdict``, followed to what it is made from: the arguments of a call, the receiver of a method unless that is
an imported name, ``self`` or ``cls``, and what a comprehension iterates. A scope is failed when it:

* reads ``.content`` itself;
* neither passes the verdict to ``apply_verdict`` nor has a gate: an ``if`` whose test is, or ``or``-includes,
  ``.action != ...PASS`` or ``is not``, whose body ends in ``return`` or ``raise`` and returns nothing the original
  was built from (the arguments of an awaited call are inputs, not what it was built from);
* discards the applied value, or binds it to names no later line reads;
* calls ``apply_verdict`` in either arm of an ``isinstance`` test, or after an ``isinstance`` ``if`` that returns
  from either arm and tests the second argument or a name it was built from;
* reads the original after the inspection, other than as an argument of ``apply_verdict``, ``len``, ``isinstance``
  or another verdict-returning call, in a condition (but not as an argument of any other call there), on a path only
  PASS reaches, or after the name or attribute was bound to something else. A binding under an ``if`` counts beyond
  its branch only when the branch runs on every verdict but PASS (the test ``or``-includes ``!= PASS``, or it is the
  ``else`` of a test ``and``-including ``== PASS``), or when every path through the other branch returns, raises or
  binds the name too.

It cannot see, because it reads names and line order and not the flow of values:

* the original under a name that was neither inspected nor applied: what it was made from (``raw.body`` after
  inspecting ``strip(raw.body)``), a copy made before the inspection, a container it was put into earlier, or the
  object holding an inspected attribute (``inspect(page.markdown)``, then ``return page``);
* a gate that itself runs only under another condition; a binding in a loop, ``try``, ``match`` or ``with`` that
  may not run; an early exit decided by something other than ``isinstance`` (``type(t) is str``, ``match``, a
  predicate helper, ``continue``, ``break``); or a loop reaching an earlier line again;
* an original bound inside a condition (``if (u := t):``), carried by a raised exception, or a wrong second
  argument to ``apply_verdict``;
* an early return on a copy or part taken from the argument, or on a name it got through ``for`` or ``with``;
* a gate returning what an awaited call turned into the original (``t = await render(raw)``, ``return raw``), and a
  method on a local name that shadows an import;
* outside a condition, a call inside a harmless one (``n = len(await llm.chat(t))``).

It can fail a correct caller: any other read, such as logging the original, or a name that only chose what was
inspected (``field`` in ``page.get(field)``, a helper object in ``self.renderer.render(doc)``); a gate returning an
input of a call that is not awaited; a gate ending in ``continue`` or ``break``, or in an ``if``, ``try`` or ``with``
that returns on every path; the ``else`` of a gate; a name read only earlier in a loop or through
``global``/``nonlocal``; and an ``isinstance`` test on anything the argument was computed from.
"""

from __future__ import annotations

import ast
import copy
import sys
from typing import Callable, Iterator

_APPLY = "apply_verdict"
#: Calls that take the original without handing it on.
_HARMLESS = frozenset({_APPLY, "len", "isinstance"})
_IS_PASS = (ast.Eq, ast.Is)
_NOT_PASS = (ast.NotEq, ast.IsNot)


def chain_name(node: ast.AST | None) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        head = chain_name(node.value)
        return f"{head}.{node.attr}" if head else ""
    return ""


def call_name(node: ast.AST | None) -> str:
    """The last segment of the callee when *node* is a call, awaited or not."""
    node = node.value if isinstance(node, ast.Await) else node
    return chain_name(node.func).rsplit(".", 1)[-1] if isinstance(node, ast.Call) else ""


def assignments(nodes: list[ast.AST]) -> Iterator[tuple[str, ast.AST]]:
    for node in nodes:
        if isinstance(node, ast.Assign):
            yield from ((chain_name(target), node.value) for target in node.targets)
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
            yield chain_name(node.target), node.value


def _ids(*trees: ast.AST) -> set[int]:
    return {id(n) for tree in trees for n in ast.walk(tree)}


def _applications(nodes: list[ast.AST], verdict: str) -> list[ast.Call]:
    """The ``apply_verdict(verdict, ...)`` calls in *nodes*."""
    calls = (n for n in nodes if isinstance(n, ast.Call) and call_name(n) == _APPLY)
    return [c for c in calls if c.args and chain_name(c.args[0]) == verdict]


def _applied_to(call: ast.Call) -> list[ast.expr]:
    return [*call.args[1:2], *(k.value for k in call.keywords if k.arg == "result")]


def file_imports(tree: ast.Module) -> frozenset[str]:
    """What the file imports: a method on one of these is not a method on the content."""
    aliases = (a for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names)
    return frozenset((a.asname or a.name).split(".")[0] for a in aliases)


def _comprehension_roots(expr: ast.AST, modules: frozenset[str]) -> set[str]:
    """What a comprehension is made from: what it iterates, and whatever else its element reads."""
    first, *rest = expr.generators
    elements = [expr.key, expr.value] if isinstance(expr, ast.DictComp) else [expr.elt]
    inner = {root for part in [*elements, *(g.iter for g in rest)] for root in _roots(part, modules)}
    targets = {name for generator in expr.generators for name in _names(generator.target)}
    return _roots(first.iter, modules) | {root for root in inner if root.split(".")[0] not in targets}


def _call_roots(call: ast.Call, modules: frozenset[str]) -> set[str]:
    """What a call's result is made from: its arguments, and the value whose method it is."""
    parts = [*call.args, *(k.value for k in call.keywords)]
    if isinstance(call.func, ast.Attribute):
        receiver = chain_name(call.func.value)
        if receiver not in ("self", "cls") and receiver.split(".")[0] not in modules:
            parts.append(call.func.value)
    return {root for part in parts for root in _roots(part, modules)}


def _roots(expr: ast.AST, modules: frozenset[str]) -> set[str]:
    """The names or ``a.b`` chains whose value *expr* is made from."""
    if chain_name(expr):
        return {chain_name(expr)}
    if isinstance(expr, (ast.Attribute, ast.Subscript)):
        return _roots(expr.value, modules)
    if isinstance(expr, ast.Call):
        return _call_roots(expr, modules)
    if isinstance(expr, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
        return _comprehension_roots(expr, modules)
    parts = [c for c in ast.iter_child_nodes(expr) if isinstance(c, ast.expr)]
    return {root for part in parts for root in _roots(part, modules)}


def _without_awaited_inputs(value: ast.expr) -> ast.expr:
    """A copy of *value* in which no awaited call has arguments: ``url`` in ``(await fetch(url)).text``."""
    copied = copy.deepcopy(value)
    for node in ast.walk(copied):
        if isinstance(node, ast.Await) and isinstance(node.value, ast.Call):
            node.value.args, node.value.keywords = [], []
    return copied


def _carried(nodes: list[ast.AST], originals: set[str], modules: frozenset[str]) -> set[str]:
    """The originals, what they were built from, and the objects holding any of those."""
    names = set(originals)
    while True:
        chains = [name.split(".") for name in names if name.split(".")[0] not in modules]
        holders = {".".join(chain[:end]) for chain in chains for end in range(1, len(chain))} - {"self", "cls"}
        grown = names | holders
        for targets, value, _ in _bindings(nodes):
            if not any((_names(target) | {chain_name(target)}) & grown for target in targets):
                continue
            grown |= _roots(_without_awaited_inputs(value), modules)
        if grown == names:
            return names
        names = grown


def _originals(nodes: list[ast.AST], verdict: str, is_call: Callable, modules: frozenset[str]) -> tuple[set[str], int]:
    """What *verdict* was about, and the last line of the statement that inspected it."""
    inspected = [value for name, value in assignments(nodes) if name == verdict and is_call(value)]
    calls = [v.value if isinstance(v, ast.Await) else v for v in inspected]
    exprs = [e for c in calls for e in [*c.args[:1], *(k.value for k in c.keywords if k.arg == "content")]]
    exprs += [e for c in _applications(nodes, verdict) for e in _applied_to(c)]
    return {root for e in exprs for root in _roots(e, modules)}, min((v.end_lineno for v in inspected), default=0)


def _or_terms(test: ast.expr, op: type = ast.Or) -> list[ast.expr]:
    """*test* and, through *op* only, its parts."""
    if isinstance(test, ast.BoolOp) and isinstance(test.op, op):
        return [term for value in test.values for term in _or_terms(value, op)]
    return [test]


def _compares_pass(term: ast.expr, verdict: str, ops: tuple[type, ...]) -> bool:
    return (
        isinstance(term, ast.Compare)
        and chain_name(term.left) == f"{verdict}.action"
        and isinstance(term.ops[0], ops)
        and chain_name(term.comparators[0]).endswith(".PASS")
    )


def _reads(tree: ast.AST, names: set[str]) -> Iterator[ast.expr]:
    for node in ast.walk(tree):
        if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load) and chain_name(node) in names:
            yield node


def _gates(nodes: list[ast.AST], verdict: str, originals: set[str], modules: frozenset[str]) -> list[ast.If]:
    """The ``if``s that leave on anything but PASS, taking nothing of the original with them."""
    built = _carried(nodes, originals, modules)
    found = []
    for node in (n for n in nodes if isinstance(n, ast.If) and isinstance(n.body[-1], (ast.Return, ast.Raise))):
        if not any(_compares_pass(term, verdict, _NOT_PASS) for term in _or_terms(node.test)):
            continue
        exits = [n for stmt in node.body for n in ast.walk(stmt) if isinstance(n, (ast.Return, ast.Yield))]
        if not any(any(_reads(e.value, built)) for e in exits if e.value is not None):
            found.append(node)
    return found


def _pass_only(nodes: list[ast.AST], verdict: str, originals: set[str], modules: frozenset[str]) -> set[int]:
    """Nodes that run on PASS only: under ``== PASS``, or past a gate."""
    only: set[int] = set()
    for node in (n for n in nodes if isinstance(n, (ast.If, ast.IfExp))):
        if any(_compares_pass(term, verdict, _IS_PASS) for term in _or_terms(node.test, ast.And)):
            only |= _ids(*(node.body if isinstance(node, ast.If) else [node.body]))
    for gate in _gates(nodes, verdict, originals, modules):
        only |= {id(n) for n in nodes if getattr(n, "lineno", 0) > gate.end_lineno}
    return only


def _bound_names(stmt: ast.AST) -> set[str]:
    targets = stmt.targets if isinstance(stmt, ast.Assign) else [getattr(stmt, "target", None)]
    parts = [part for target in targets for part in (target.elts if isinstance(target, ast.Tuple) else [target])]
    return {chain_name(part) for part in parts if chain_name(part)}


def _always_leaves(block: list[ast.stmt], name: str, clean: set[int]) -> bool:
    """Whether every path through *block* returns, raises or binds *name* to something else."""
    return any(
        isinstance(stmt, (ast.Return, ast.Raise))
        or (id(stmt) in clean and name in _bound_names(stmt))
        or (
            isinstance(stmt, ast.If)
            and _always_leaves(stmt.body, name, clean)
            and _always_leaves(stmt.orelse, name, clean)
        )
        for stmt in block
    )


def _clean_spans(
    nodes: list[ast.AST], stmt: ast.AST, name: str, clean: set[int], verdict: str
) -> Iterator[tuple[int, int]]:
    """Line ranges ``(after, to]`` where every path there has bound *name* as *stmt* or its sibling did."""
    after = stmt.end_lineno
    enclosing = [n for n in nodes if isinstance(n, ast.If) and id(stmt) in _ids(*n.body, *n.orelse)]
    for node in sorted(enclosing, key=lambda n: n.lineno, reverse=True):
        in_body = id(stmt) in _ids(*node.body)
        own, other = (node.body, node.orelse) if in_body else (node.orelse, node.body)
        yield after, own[-1].end_lineno
        terms = _or_terms(node.test, ast.Or if in_body else ast.And)
        unpassed = any(_compares_pass(term, verdict, _NOT_PASS if in_body else _IS_PASS) for term in terms)
        if not unpassed and not _always_leaves(other, name, clean):
            return
        after = node.end_lineno
    yield after, sys.maxsize


def _rebound(
    nodes: list[ast.AST], verdict: str, originals: set[str], allowed: set[int], inspected_at: int
) -> dict[str, list[tuple[int, int]]]:
    """Where each name no longer holds the original: the spans after it was bound to something else."""
    bound = [n for n in nodes if isinstance(n, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and n.value is not None]
    clean = [n for n in bound if n.value.end_lineno > inspected_at]
    clean = [n for n in clean if all(id(r) in allowed for r in _reads(n.value, originals))]
    ids = {id(n) for n in clean}
    spans: dict[str, list[tuple[int, int]]] = {}
    for stmt in clean:
        for name in _bound_names(stmt):
            spans.setdefault(name, []).extend(_clean_spans(nodes, stmt, name, ids, verdict))
    return spans


def _keeps(call: ast.AST, is_call: Callable) -> bool:
    """Whether *call* takes the original without handing it on."""
    return call_name(call) in _HARMLESS or is_call(call)


def _handed_in_conditions(tests: list[ast.expr], is_call: Callable) -> set[int]:
    """What a condition hands to another call: the innermost call taking a value as an argument decides."""
    handed: set[int] = set()
    for test in tests:
        own: set[int] = set()
        for call in (n for n in ast.walk(test) if isinstance(n, ast.Call)):  # outer calls come first
            arguments = _ids(*call.args, *(k.value for k in call.keywords))
            own = own - arguments if _keeps(call, is_call) else own | arguments
        handed |= own
    return handed


def _handed_out(nodes: list[ast.AST], verdict: str, is_call: Callable, modules: frozenset[str]) -> Iterator[int]:
    """Lines where the original goes on after the inspection."""
    originals, inspected_at = _originals(nodes, verdict, is_call, modules)
    tests = [n.test for n in nodes if isinstance(n, (ast.If, ast.IfExp, ast.While, ast.Assert))]
    allowed = _ids(*tests, *(n for n in nodes if isinstance(n, ast.Call) and _keeps(n, is_call)))
    allowed -= _handed_in_conditions(tests, is_call)
    allowed |= _pass_only(nodes, verdict, originals, modules)
    rebound = _rebound(nodes, verdict, originals, allowed, inspected_at)
    for node in nodes:
        if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load):
            name = chain_name(node)
            if name in originals and node.lineno > inspected_at and id(node) not in allowed:
                if not any(after < node.lineno <= to for after, to in rebound.get(name, [])):
                    yield node.lineno


def _names(node: ast.AST) -> set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def _bindings(nodes: list[ast.AST]) -> Iterator[tuple[list[ast.expr], ast.expr, int]]:
    """``(targets, value, line)`` for every ``=``, annotated ``=`` and ``:=`` in *nodes*."""
    for node in nodes:
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            yield targets, node.value, node.lineno


def _built_from(nodes: list[ast.AST], expr: ast.expr) -> set[str]:
    """The names in *expr*, and every name those were assigned from."""
    names = _names(expr)
    while True:
        grown = set(names)
        for targets, value, _ in _bindings(nodes):
            if any(_names(target) & names for target in targets):
                grown |= _names(value)
        if grown == names:
            return names
        names = grown


def _type_gated(nodes: list[ast.AST], argument: set[str]) -> set[int]:
    """Nodes a structured result may never reach: in an ``isinstance`` arm, or past a return on *argument*'s type."""
    gated: set[int] = set()
    for node in (n for n in nodes if isinstance(n, (ast.If, ast.IfExp))):
        checks = [n for n in ast.walk(node.test) if isinstance(n, ast.Call) and call_name(n) == "isinstance"]
        if not checks:
            continue
        is_statement = isinstance(node, ast.If)
        arms = [*node.body, *node.orelse] if is_statement else [node.body, node.orelse]
        gated |= _ids(*arms)
        tested = {name for check in checks if check.args for name in _names(check.args[0])}
        if is_statement and tested & argument and any(isinstance(n, ast.Return) for a in arms for n in ast.walk(a)):
            gated |= {id(n) for n in nodes if getattr(n, "lineno", 0) > node.end_lineno}
    return gated


def _value_itself(node: ast.AST) -> Iterator[ast.AST]:
    """*node* and whatever it is made of, up to a call or ``yield``: those hand the value to someone else."""
    yield node
    if not isinstance(node, (ast.Call, ast.Yield, ast.YieldFrom)):
        for part in ast.iter_child_nodes(node):
            yield from _value_itself(part)


def _unread(nodes: list[ast.AST]) -> set[int]:
    """Values that go nowhere: a bare statement, or bound only to names no later line reads."""
    lost = {id(v) for n in nodes if isinstance(n, ast.Expr) for v in _value_itself(n.value)}
    loads = [n for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)]
    for targets, value, line in _bindings(nodes):
        if not all(isinstance(t, (ast.Name, ast.Tuple)) for t in targets):
            continue  # an attribute or item is read elsewhere
        bound = {name for target in targets for name in _names(target)}
        own = _ids(value)
        if not any(n.id in bound and id(n) not in own and n.lineno >= line for n in loads):
            lost |= {id(v) for v in _value_itself(value)}
    return lost


def _gated_calls(nodes: list[ast.AST], calls: list[ast.Call]) -> Iterator[ast.Call]:
    for call in calls:
        results = _applied_to(call)
        argument = _built_from(nodes, results[0]) if results else set()
        if id(call) in _type_gated(nodes, argument):
            yield call


def kept(nodes: list[ast.AST], verdicts: set[str], is_call: Callable, modules: frozenset[str]) -> set[tuple[int, str]]:
    """``(line, why)`` for each way one scope can let the original through after QUARANTINE."""
    found: set[tuple[int, str]] = set()
    lost = _unread(nodes)
    for node in nodes:
        if isinstance(node, ast.Attribute) and node.attr == "content":
            if chain_name(node.value) in verdicts or is_call(node.value):
                found.add((node.lineno, "reads .content itself"))
    for name in verdicts:
        calls = _applications(nodes, name)
        if not calls and not _gates(nodes, name, _originals(nodes, name, is_call, modules)[0], modules):
            found.add((0, f"never applies {name}"))
        found |= {(c.lineno, "discards the applied value") for c in calls if id(c) in lost}
        found |= {(c.lineno, "applies only for some types") for c in _gated_calls(nodes, calls)}
        found |= {(line, "hands out the original") for line in _handed_out(nodes, name, is_call, modules)}
    return found
