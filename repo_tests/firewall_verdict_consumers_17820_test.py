# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every reader of a firewall verdict's ``.blocked`` reads ``.escalated`` in the same condition (#17820).

It also turns the verdict into a value through ``apply_verdict``, so that no caller keeps the original after
QUARANTINE (#23706). A scope holding a verdict is failed when it reads ``.content`` itself; when it neither
passes the verdict to ``apply_verdict`` nor returns or raises in an ``if`` whose test is, or ``or``-includes,
``.action != ...PASS``; when the applied value is discarded or bound to names no later line reads; or when the call
sits in either arm of an ``isinstance`` test, or follows an ``isinstance`` ``if`` that returns from either arm and
tests ``apply_verdict``'s second argument or a name it was built from.

It does not see: an original returned although the applied value is also used (``log(apply_verdict(v, t))``
then ``return t``); what the second argument is; a call made conditional by anything but ``isinstance``
(a flag, ``type(t) is str``, ``match``, a predicate helper); an early return on a copy or part taken from the
argument (``u = t``, then testing ``u``), or on a name the argument got through ``for``, ``with`` or ``+=``; an early
``continue`` or ``break``; or a ``!= PASS`` body that itself returns the original.

It can fail a correct caller: a ``!= PASS`` body ending in ``continue`` or ``break`` does not count as
withholding (code after the loop can still return the original), and a name read only earlier in a loop, or
through ``global``/``nonlocal``, counts as unread. It also fails a ``!= PASS`` body whose last statement is an ``if``,
``try`` or ``with`` that returns on every path; an ``apply_verdict`` in an arm of an unrelated ``isinstance``
test; and an early return on the type of anything the argument was computed from, such as ``url`` or ``self.x``
after ``t = await self.run(url)``.

An escalated verdict has ``blocked=False``, so a caller testing ``blocked`` alone carries on with content
the firewall withheld. Scanned: tracked Python under ``autobot-backend``, ``autobot-slm-backend`` and
``autobot_shared``, without test files (``is_test_filename``, or a ``/tests/`` directory).

Followed, within one function (nested ones included) or module-level code:

* a name or ``a.b`` chain assigned (``=``, annotated, ``:=``) from ``.inspect(...)`` on a firewall, meaning
  its constructor, a name assigned from one or annotated ``ContentFirewall``, or any ``source=ContentSource.X``;
* one assigned from a call, by name, to a module-level function annotated ``-> FirewallVerdict``;
* one assigned from ``self.m(...)`` or ``cls.m(...)`` where a class in the same file annotates ``m`` that way;
* a parameter annotated ``FirewallVerdict``, and ``.blocked`` read straight off such a call.

Not followed: aliases (``w = v``) and tuple unpacking; a verdict stored in one function and read in another
(``self.x``); a wrapper without the annotation; a verdict-returning method called on another object or
inherited from another file; a verdict passed to an unannotated parameter, kept in a container or read with
``getattr``; and gates on ``.action`` (such as ``== FirewallAction.BLOCK``), which this does not check.
"""

from __future__ import annotations

import ast
import functools
from pathlib import Path
from typing import Callable, Iterator

import pytest
from repo_tests._paths import repo_root

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import tracked_paths

_ROOTS = ("autobot-backend", "autobot-slm-backend", "autobot_shared")
_FIREWALL_MODULE = "autobot-backend/security/content_firewall.py"
_APPLY = "apply_verdict"
_CONSTRUCTORS = frozenset({"get_content_firewall", "ContentFirewall"})
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
#: Consumer functions outside the firewall module today; fewer means the scan lost sight of one.
_MIN_CONSUMERS = 7


def _dotted(node: ast.AST | None) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        head = _dotted(node.value)
        return f"{head}.{node.attr}" if head else ""
    return ""


def _call_name(node: ast.AST | None) -> str:
    """The last segment of the callee when *node* is a call, awaited or not."""
    node = node.value if isinstance(node, ast.Await) else node
    return _dotted(node.func).rsplit(".", 1)[-1] if isinstance(node, ast.Call) else ""


def _annotated(node: ast.AST | None, name: str) -> bool:
    return node is not None and name in ast.unparse(node)


def verdict_functions(source: str) -> set[str]:
    """Module-level functions annotated as returning a ``FirewallVerdict``."""
    body = parse_cache.parse(source).body
    return {n.name for n in body if isinstance(n, _FUNCTIONS) and _annotated(n.returns, "FirewallVerdict")}


def verdict_methods(tree: ast.Module) -> set[str]:
    """``self.m`` / ``cls.m`` for methods of this file annotated as returning a ``FirewallVerdict``.

    Only through ``self``/``cls``, so a common method name elsewhere is not a producer. ``inspect`` is left
    to the receiver rule, or every ``.inspect()`` call would match.
    """
    methods = (n for c in ast.walk(tree) if isinstance(c, ast.ClassDef) for n in c.body if isinstance(n, _FUNCTIONS))
    names = {n.name for n in methods if n.name != "inspect" and _annotated(n.returns, "FirewallVerdict")}
    return {f"{receiver}.{name}" for receiver in ("self", "cls") for name in names}


def _assignments(nodes: list[ast.AST]) -> Iterator[tuple[str, ast.AST]]:
    for node in nodes:
        if isinstance(node, ast.Assign):
            yield from ((_dotted(target), node.value) for target in node.targets)
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
            yield _dotted(node.target), node.value


def _firewall_handles(tree: ast.Module) -> set[str]:
    """Names that hold a firewall: assigned from its constructors, or annotated as one."""
    nodes = list(ast.walk(tree))
    held = {name for name, value in _assignments(nodes) if _call_name(value) in _CONSTRUCTORS}
    return held | {n.arg for n in nodes if isinstance(n, ast.arg) and _annotated(n.annotation, "ContentFirewall")}


def _returns_verdict(node: ast.AST, handles: set[str], producers: set[str], methods: set[str]) -> bool:
    node = node.value if isinstance(node, ast.Await) else node
    if not isinstance(node, ast.Call):
        return False
    if _call_name(node) in producers or _dotted(node.func) in methods:
        return True
    if not (isinstance(node.func, ast.Attribute) and node.func.attr == "inspect"):
        return False
    receiver = node.func.value
    by_source = any(k.arg == "source" and _dotted(k.value).startswith("ContentSource.") for k in node.keywords)
    return by_source or _call_name(receiver) in _CONSTRUCTORS or _dotted(receiver) in handles


def _covered(nodes: list[ast.AST]) -> set[int]:
    """``.blocked`` reads joined to ``.escalated``: ``a or b``, or its negation ``not a and not b``."""
    covered: set[int] = set()
    for node in (n for n in nodes if isinstance(n, ast.BoolOp)):
        negated = isinstance(node.op, ast.And)
        terms: dict[str, ast.AST] = {}
        for value in node.values:
            is_not = isinstance(value, ast.UnaryOp) and isinstance(value.op, ast.Not)
            if is_not == negated:
                operand = value.operand if is_not else value
                terms[_dotted(operand)] = operand
        covered |= {
            id(term)
            for name, term in terms.items()
            if name.endswith(".blocked") and f"{name[: -len('.blocked')]}.escalated" in terms
        }
    return covered


def _own_nodes(tree: ast.Module) -> list[ast.AST]:
    """Module-level code, without the bodies of its functions."""
    found, pending = [], list(tree.body)
    while pending:
        node = pending.pop()
        if not isinstance(node, _FUNCTIONS):
            found.append(node)
            pending.extend(ast.iter_child_nodes(node))
    return found


def _scopes(tree: ast.Module, producers: set[str]) -> Iterator[tuple[str, list[ast.AST], set[str], Callable]]:
    """``(name, nodes, verdict names, is_verdict_call)`` for module-level code and every function."""
    handles, methods = _firewall_handles(tree), verdict_methods(tree)

    def is_call(node: ast.AST) -> bool:
        return _returns_verdict(node, handles, producers, methods)

    scopes = [("<module>", _own_nodes(tree), [])]
    scopes += [(f.name, list(ast.walk(f)), ast.walk(f.args)) for f in ast.walk(tree) if isinstance(f, _FUNCTIONS)]
    for scope, nodes, params in scopes:
        verdicts = {n for n, value in _assignments(nodes) if is_call(value)}
        verdicts |= {a.arg for a in params if isinstance(a, ast.arg) and _annotated(a.annotation, "FirewallVerdict")}
        yield scope, nodes, verdicts, is_call


def scan(source: str, producers: set[str]) -> tuple[set[str], set[tuple[str, int]]]:
    """``(consumers, violations)``: scopes reading a verdict's ``.blocked``, and those without ``.escalated``."""
    consumers: set[str] = set()
    violations: set[tuple[str, int]] = set()
    for scope, nodes, verdicts, is_call in _scopes(parse_cache.parse(source), producers):
        covered = _covered(nodes)
        for node in nodes:
            if not (isinstance(node, ast.Attribute) and node.attr == "blocked"):
                continue
            if _dotted(node.value) in verdicts or is_call(node.value):
                consumers.add(scope)
                if id(node) not in covered:
                    violations.add((scope, node.lineno))
    return consumers, violations


def _applications(nodes: list[ast.AST], verdict: str) -> list[ast.Call]:
    """The ``apply_verdict(verdict, ...)`` calls in *nodes*."""
    calls = (n for n in nodes if isinstance(n, ast.Call) and _call_name(n) == _APPLY)
    return [c for c in calls if c.args and _dotted(c.args[0]) == verdict]


def _or_terms(test: ast.expr) -> list[ast.expr]:
    """*test* and, through ``or`` only, its parts: each alone is enough to enter the branch."""
    if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.Or):
        return [term for value in test.values for term in _or_terms(value)]
    return [test]


def _withholds_unpassed(nodes: list[ast.AST], verdict: str) -> bool:
    """Whether an ``if`` on ``verdict.action != ...PASS`` returns or raises, keeping only a passed original."""
    return any(
        isinstance(term, ast.Compare)
        and _dotted(term.left) == f"{verdict}.action"
        and isinstance(term.ops[0], ast.NotEq)
        and _dotted(term.comparators[0]).endswith(".PASS")
        for node in nodes
        if isinstance(node, ast.If) and isinstance(node.body[-1], (ast.Return, ast.Raise))
        for term in _or_terms(node.test)
    )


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
        checks = [n for n in ast.walk(node.test) if isinstance(n, ast.Call) and _call_name(n) == "isinstance"]
        if not checks:
            continue
        is_statement = isinstance(node, ast.If)
        arms = [*node.body, *node.orelse] if is_statement else [node.body, node.orelse]
        gated |= {id(n) for arm in arms for n in ast.walk(arm)}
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
        own = {id(n) for n in ast.walk(value)}
        if not any(n.id in bound and id(n) not in own and n.lineno >= line for n in loads):
            lost |= {id(v) for v in _value_itself(value)}
    return lost


def _gated_calls(nodes: list[ast.AST], calls: list[ast.Call]) -> Iterator[ast.Call]:
    for call in calls:
        results = [*call.args[1:2], *(k.value for k in call.keywords if k.arg == "result")]
        argument = _built_from(nodes, results[0]) if results else set()
        if id(call) in _type_gated(nodes, argument):
            yield call


def scan_application(source: str, producers: set[str]) -> set[tuple[str, int, str]]:
    """``(scope, line, why)`` for each way a scope can let the original through after QUARANTINE (#23706)."""
    found: set[tuple[str, int, str]] = set()
    for scope, nodes, verdicts, is_call in _scopes(parse_cache.parse(source), producers):
        lost = _unread(nodes)
        for node in nodes:
            if isinstance(node, ast.Attribute) and node.attr == "content":
                if _dotted(node.value) in verdicts or is_call(node.value):
                    found.add((scope, node.lineno, "reads .content itself"))
        for name in verdicts:
            calls = _applications(nodes, name)
            if not calls and not _withholds_unpassed(nodes, name):
                found.add((scope, 0, f"never applies {name}"))
            found |= {(scope, c.lineno, "discards the applied value") for c in calls if id(c) in lost}
            found |= {(scope, c.lineno, "applies only for some types") for c in _gated_calls(nodes, calls)}
    return found


@functools.lru_cache(maxsize=1)
def _tree_scan() -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    root: Path = repo_root()
    sources = {
        rel: (root / rel).read_text(encoding="utf-8")
        for rel in tracked_paths(root, *_ROOTS)
        if rel.endswith(".py") and not is_test_filename(rel) and "/tests/" not in rel
    }
    producers: set[str] = set()
    for source in sources.values():
        if "FirewallVerdict" in source:
            producers |= verdict_functions(source)
    markers = {"FirewallVerdict", "ContentFirewall", "ContentSource", "content_firewall", *producers}
    consumers, violations, unapplied = [], [], []
    for rel, source in sources.items():
        if any(marker in source for marker in markers):
            found, bad = scan(source, producers)
            consumers += [f"{rel}::{name}" for name in found]
            violations += [f"{rel}:{line} ({name})" for name, line in bad]
            if rel != _FIREWALL_MODULE:  # it is what applies a verdict
                kept = scan_application(source, producers)
                unapplied += [f"{rel}:{line} ({name}: {why})" for name, line, why in kept]
    return tuple(sorted(consumers)), tuple(sorted(violations)), tuple(sorted(unapplied))


_CALL = "async def f(t):\n    v = await get_content_firewall().inspect(t)\n"


@pytest.mark.parametrize(
    "condition", ["v.blocked or v.escalated", "v.escalated or v.blocked", "not v.blocked and not v.escalated"]
)
def test_a_consumer_reading_both_passes(condition: str) -> None:
    assert scan(f"{_CALL}    if {condition}:\n        return ''\n", set()) == ({"f"}, set())


@pytest.mark.parametrize("condition", ["v.blocked", "not v.blocked", "v.blocked and v.escalated", "v.blocked or x"])
def test_a_consumer_reading_only_blocked_fails(condition: str) -> None:
    assert scan(f"{_CALL}    if {condition}:\n        return ''\n", set()) == ({"f"}, {("f", 3)})


@pytest.mark.parametrize(
    "source",
    [
        "async def f(t):\n    v = await inspect_rag_context(t)\n    return v.blocked\n",
        "def f(v: FirewallVerdict):\n    return v.blocked\n",
        "async def f(t):\n    fw = get_content_firewall()\n    v = await fw.inspect(t)\n    return v.blocked\n",
        "async def f(self, t):\n    v = await self.w.inspect(t, source=ContentSource.WEB)\n    return v.blocked\n",
        "async def f(t):\n    return (await get_content_firewall().inspect(t)).blocked\n",
    ],
)
def test_every_way_of_obtaining_a_verdict_is_followed(source: str) -> None:
    consumers, violations = scan(source, {"inspect_rag_context"})
    assert consumers == {"f"} and violations


_METHOD = "class A:\n    async def {name}(self, t) -> FirewallVerdict: ...\n    async def f(self, t):\n"


@pytest.mark.parametrize("receiver", ["self", "cls"])
def test_an_annotated_method_is_a_producer(receiver: str) -> None:
    body = f"        v = await {receiver}._check(t)\n        return v.blocked\n"
    assert scan(_METHOD.format(name="_check") + body, set()) == ({"f"}, {("f", 5)})


@pytest.mark.parametrize(("name", "call"), [("_check", "other._check(t)"), ("inspect", "self.inspect(t)")])
def test_a_shared_method_name_does_not_make_other_calls_producers(name: str, call: str) -> None:
    body = f"        r = await {call}\n        return r.blocked\n"
    assert scan(_METHOD.format(name=name) + body, set()) == (set(), set())


def test_another_result_type_with_a_blocked_attribute_is_not_a_verdict() -> None:
    assert scan("def f(t):\n    r = pipeline.inspect(t)\n    return r.blocked\n", set()) == (set(), set())


def test_the_firewall_module_declares_the_shared_inspection_function() -> None:
    source = (repo_root() / _FIREWALL_MODULE).read_text(encoding="utf-8")
    assert "inspect_rag_context" in verdict_functions(source)


def test_the_scan_sees_the_real_consumers() -> None:
    consumers, _, _ = _tree_scan()
    outside = [c for c in consumers if not c.startswith(_FIREWALL_MODULE)]
    assert len(outside) >= _MIN_CONSUMERS, f"#17820: found only {outside}"


def test_no_consumer_reads_blocked_without_escalated() -> None:
    _, violations, _ = _tree_scan()
    assert not violations, (
        f"#17820: {list(violations)} read a firewall verdict's `.blocked` without `.escalated` in the same "
        "condition; an escalated verdict has blocked=False, so withheld content would be used."
    )


_GUARDED = f"{_CALL}    if v.blocked or v.escalated:\n        return ''\n"


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ("    return t\n", "never applies v"),
        ("    return v.content if isinstance(t, str) else t\n", "reads .content itself"),
        ("    apply_verdict(v, t)\n    return t\n", "discards the applied value"),
        ("    if isinstance(t, str):\n        t = apply_verdict(v, t)\n    return t\n", "applies only for some types"),
        ("    return apply_verdict(v, t) if isinstance(t, str) else t\n", "applies only for some types"),
        ("    if v.action == FirewallAction.PASS:\n        return t\n    return t\n", "never applies v"),
        ("    t2 = apply_verdict(v, t)\n    return t\n", "discards the applied value"),
        ("    t = apply_verdict(v, t)\n    return other\n", "discards the applied value"),
        (
            "    if not isinstance(t, str):\n        return t\n    return apply_verdict(v, t)\n",
            "applies only for some types",
        ),
        ("    return t if not isinstance(t, str) else apply_verdict(v, t)\n", "applies only for some types"),
        (
            "    if not isinstance(t, str):\n        pass\n    else:\n        t = apply_verdict(v, t)\n    return t\n",
            "applies only for some types",
        ),
        ("    if v.action != FirewallAction.PASS:\n        logger.warning('x')\n    return t\n", "never applies v"),
        ("    if v.action != FirewallAction.PASS and t:\n        return ''\n    return t\n", "never applies v"),
        (
            "    if isinstance(t, str):\n        log(t)\n    else:\n        return t\n    return apply_verdict(v, t)\n",
            "applies only for some types",
        ),
        (
            "    u = t.body\n    if not isinstance(t, Page):\n        return t\n    return apply_verdict(v, u)\n",
            "applies only for some types",
        ),
        (
            "    for x in t:\n        if v.action != FirewallAction.PASS:\n            break\n    return t\n",
            "never applies v",
        ),
        ("    x = {'r': [apply_verdict(v, t)]}\n    return t\n", "discards the applied value"),
        ("    x = f'{apply_verdict(v, t)}'\n    return t\n", "discards the applied value"),
        (
            "    if not isinstance(t, str):\n        return t\n    return apply_verdict(v, result=t)\n",
            "applies only for some types",
        ),
    ],
)
def test_a_caller_that_can_keep_the_original_fails(body: str, reason: str) -> None:
    assert reason in {why for _, _, why in scan_application(_GUARDED + body, set())}


@pytest.mark.parametrize(
    "body",
    [
        "    t = apply_verdict(v, t)\n    return t\n",
        "    return apply_verdict(v, t)\n",
        "    if v.action != FirewallAction.PASS:\n        return ''\n    return t\n",
        "    if t is None or v.action != FirewallAction.PASS:\n        log(t)\n        return ''\n    return t\n",
        "    if v.action != FirewallAction.PASS:\n        raise ValueError\n    return t\n",
        "    if isinstance(t, str):\n        log(t)\n    return apply_verdict(v, t)\n",
        "    safe = apply_verdict(v, t)\n    log(len(safe))\n    return safe\n",
        "    if not isinstance(url, str):\n        return ''\n    return apply_verdict(v, t)\n",
        "    resp = await llm.chat(apply_verdict(v, t))\n    return ''\n",
        "    yield apply_verdict(v, t)\n",
    ],
)
def test_a_caller_that_applies_the_verdict_passes(body: str) -> None:
    assert scan_application(_GUARDED + body, set()) == set()


def test_no_caller_keeps_the_original_after_quarantine() -> None:
    _, _, unapplied = _tree_scan()
    assert not unapplied, f"#23706: {list(unapplied)}; take the value from `apply_verdict(verdict, result)`."
