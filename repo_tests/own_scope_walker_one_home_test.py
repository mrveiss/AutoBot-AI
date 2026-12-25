# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Walking one Python scope without entering nested scopes has ONE home: ``autobot_shared/ast_own_scope.py`` (#23553).

Private copies of that walk disagreed about which scopes are nested, so a guard on a narrow copy
counted a lambda's or a nested class's bindings as the enclosing function's.

**What is flagged.** A function that (1) reads ``ast.iter_child_nodes`` / ``ast.iter_fields``,
(2) drives its own traversal, with a ``while`` loop or by calling itself, and (3) stops at a function:
an ``isinstance`` test naming ``FunctionDef`` / ``AsyncFunctionDef`` (directly, through a module
constant or ``SCOPE_NODES``, or held in a name) that abandons the node (``continue``, an empty ``return``,
or a work list fed only in the ``else``), or that reads the children on the non-function side only. It is cleared
only when the statements after that test walk the same node whatever its type.

**Zero tolerance, no file list.** A traversal that is a DIFFERENT question says so on the line above
its ``def``: ``# scope-walk: <what it answers instead>``. Only the home itself is not swept.

**Limits.** ``ast.NodeVisitor`` subclasses, ``ast.walk`` with a set of excluded nodes, ``match``
statements, a ``for`` over a growing list, a test hidden in a helper predicate, and a traversal split across
two functions are not seen. An enclosing-name labeller is not flagged: it enters every scope.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from autobot_shared.ast_own_scope import scope_nodes
from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

HOME = "autobot_shared/ast_own_scope.py"
_WALKS = frozenset({"iter_child_nodes", "iter_fields"})
_DEF_NAMES = frozenset({"FunctionDef", "AsyncFunctionDef"})
_WIDER_NAMES = frozenset({"Lambda", "ClassDef"})
_SHARED = {"SCOPE_NODES": _DEF_NAMES | _WIDER_NAMES}
_MARKER = re.compile(r"#\s*scope-walk:\s*\S")


def _type_names(expr: ast.AST, constants: dict) -> set:
    """The ``ast`` class names an ``isinstance`` second argument spells, through module constants."""
    found: set = set()
    for node in ast.walk(expr):
        if isinstance(node, ast.Attribute):
            found.add(node.attr)
        elif isinstance(node, ast.Name):
            found |= constants.get(node.id, set())
    return found


def _constants(tree: ast.Module) -> dict:
    """Module-level names bound to node types, in file order so one constant may splat another."""
    table = dict(_SHARED)
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            names = _type_names(stmt.value, table) & (_DEF_NAMES | _WIDER_NAMES)
            if names:
                table[stmt.targets[0].id] = names
    return table


def _scope_tests(test: ast.expr, known: tuple, negated: bool = False):
    """``(negated, type names)`` of every function-type test in *test*: an ``isinstance``, or a name holding one."""
    constants, flags = known
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        yield from _scope_tests(test.operand, known, not negated)
    elif isinstance(test, ast.BoolOp):
        for value in test.values:
            yield from _scope_tests(value, known, negated)
    elif isinstance(test, ast.NamedExpr):
        yield from _scope_tests(test.value, known, negated)
    elif isinstance(test, ast.Name):
        yield from ((negated != inner, names) for inner, names in flags.get(test.id, ()))
    elif isinstance(test, ast.Call) and getattr(test.func, "id", "") == "isinstance" and len(test.args) == 2:
        names = _type_names(test.args[1], constants)
        if names & _DEF_NAMES:
            yield negated, names


def _flags(nodes: list, constants: dict) -> dict:
    """Names assigned from a function-type test (``nested = isinstance(node, ...)``), in source order."""
    flags: dict = {}
    for node in nodes:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)):
            target = node.target
        else:
            continue
        if isinstance(target, ast.Name) and node.value is not None:
            tests = list(_scope_tests(node.value, (constants, flags)))
            if tests:
                flags[target.id] = tests
    return flags


def _leaves(body: list, name: str) -> bool:
    """A branch that abandons the node: it ends in ``continue`` or an empty ``return`` and goes no further in."""
    stmt = body[-1]
    if _descends(body, name):
        return False
    if not isinstance(stmt, ast.Return):
        return isinstance(stmt, ast.Continue)
    value = stmt.value
    if isinstance(value, (ast.List, ast.Tuple)):
        return not value.elts
    return value is None or (isinstance(value, ast.Constant) and value.value in (None, False))


def _queues(body: list) -> bool:
    """A branch that puts something on a work list."""
    calls = (node for stmt in body for node in ast.walk(stmt) if isinstance(node, ast.Call))
    return any(_called(call) in {"append", "extend"} for call in calls)


def _called(call: ast.Call) -> str:
    return getattr(call.func, "attr", getattr(call.func, "id", ""))


def _descends(body: list, name: str) -> bool:
    """A branch that goes on into the node: it reads the children or calls the walker again."""
    calls = (node for stmt in body for node in ast.walk(stmt) if isinstance(node, ast.Call))
    return any(_called(call) in _WALKS | {name} for call in calls)


def _enters_later(node: ast.If, name: str, siblings: list) -> bool:
    """``if not isinstance(child, F): ...; continue`` followed by an unconditional walk of that same ``child``.

    A later walk under a further test, or a plain read of the children, still leaves some functions out.
    """
    tested = {
        call.args[0].id
        for call in ast.walk(node.test)
        if isinstance(call, ast.Call) and call.args and isinstance(call.args[0], ast.Name)
    }
    later = [stmt for stmt in siblings[siblings.index(node) + 1 :] + node.orelse if isinstance(stmt, ast.Expr)]
    calls = (part for stmt in later for part in ast.walk(stmt) if isinstance(part, ast.Call))
    return any(
        _called(call) == name and any(isinstance(arg, ast.Name) and arg.id in tested for arg in call.args)
        for call in calls
    )


def _blocks(nodes: list) -> dict:
    """``id(statement)`` -> the statement list that holds it, for the ``if`` statements among *nodes*."""
    lists = (value for node in nodes for value in vars(node).values() if isinstance(value, list))
    return {id(stmt): block for block in lists for stmt in block if isinstance(stmt, ast.If)}


def _skipped_by_if(node: ast.If, name: str, known: tuple, siblings: list) -> set:
    entered = _enters_later(node, name, siblings)
    otherwise = (_queues(node.orelse) or _descends(node.orelse, name)) and not _descends(node.body, name)
    skipped: set = set()
    for negated, names in _scope_tests(node.test, known):
        if (_descends(node.body, name) and not entered) if negated else _leaves(node.body, name) or otherwise:
            skipped |= names
    return skipped


def _skipped_by_choice(node: ast.IfExp, name: str, known: tuple) -> set:
    """A conditional expression that reads the children on the non-function side only."""
    skipped: set = set()
    for negated, names in _scope_tests(node.test, known):
        function_side, other = (node.orelse, node.body) if negated else (node.body, node.orelse)
        if _descends([other], name) and not _descends([function_side], name):
            skipped |= names
    return skipped


def _pruned(fn: ast.AST, nodes: list, constants: dict) -> set:
    """The type names *fn* refuses to descend into, empty when it prunes at no function."""
    known = (constants, _flags(nodes, constants))
    blocks = _blocks([fn, *nodes])
    skipped: set = set()
    for node in nodes:
        if isinstance(node, ast.If):
            skipped |= _skipped_by_if(node, fn.name, known, blocks.get(id(node), [node]))
        elif isinstance(node, ast.IfExp):
            skipped |= _skipped_by_choice(node, fn.name, known)
        elif isinstance(node, ast.comprehension):
            tests = (found for test in node.ifs for found in _scope_tests(test, known))
            skipped |= {name for negated, names in tests if negated for name in names}
    return skipped


def _drives_itself(fn: ast.AST, nodes: list) -> bool:
    calls = {_called(node) for node in nodes if isinstance(node, ast.Call)}
    return bool(calls & _WALKS) and (fn.name in calls or any(isinstance(node, ast.While) for node in nodes))


def _marked(fn: ast.AST, lines: list) -> bool:
    first = min([fn.lineno, *(d.lineno for d in fn.decorator_list)])
    return any(_MARKER.search(line) for line in lines[max(first - 2, 0) : fn.lineno])


def private_walkers(source: str) -> list:
    """``(function name, line)`` of each own-scope walker *source* defines for itself."""
    tree = parse_cache.parse(source)
    constants, lines = _constants(tree), source.splitlines()
    found = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        nodes = list(scope_nodes(fn, enter=(ast.Lambda,)))
        if not _drives_itself(fn, nodes):
            continue
        skipped = _pruned(fn, nodes, constants)
        if skipped and not _marked(fn, lines):
            found.append((fn.name, fn.lineno))
    return sorted(found, key=lambda pair: pair[1])


def _python_files(root: Path) -> list[str]:
    try:
        return tracked_paths(root, "*.py")
    except EmptyEnumeration:
        return []  # the declared fraction below raises the typed refusal for an empty tree


def _python_file_count(root: Path) -> int:
    """The same population without the GLOB: every tracked file, filtered by suffix in Python."""
    try:
        return sum(1 for rel in tracked_paths(root) if rel.endswith(".py"))
    except EmptyEnumeration:
        return 0


#: Every tracked .py file, so the fraction is 1.0 and no floor needs re-pinning as the tree grows.
REACH = declare(
    "own-scope-walker-one-home-23553",
    discover=_python_files,
    reference=_python_file_count,
    min_fraction=1.0,
    what="tracked python files swept for a private own-scope walker",
)


def test_no_private_own_scope_walker() -> None:
    root = repo_root()
    files = REACH.examined(root)
    found = []
    for rel in files:
        if rel == HOME:
            continue
        source = (root / rel).read_text(encoding="utf-8", errors="replace")
        if any(walk in source for walk in _WALKS):
            found.extend(f"{rel}:{line} {name}" for name, line in private_walkers(source))
    REACH.completed(files, root)
    assert not found, (
        "#23553: use scope_nodes / block_nodes from autobot_shared/ast_own_scope.py, or say on a "
        "'# scope-walk:' line what different question the traversal answers:\n  " + "\n  ".join(found)
    )


_STACK = (
    "def _walk(scope):\n"
    "    stack = list(ast.iter_child_nodes(scope))\n"
    "    while stack:\n"
    "        node = stack.pop()\n"
    "        yield node\n"
    "        if not isinstance(node, {types}):\n"
    "            stack.extend(ast.iter_child_nodes(node))\n"
)

PRIVATE_COPIES = {
    "def-only stack": _STACK.format(types="(ast.FunctionDef, ast.AsyncFunctionDef)"),
    "through a module constant": "_FUNCS = (ast.FunctionDef,)\n" + _STACK.format(types="(*_FUNCS, ast.Lambda)"),
    "through the shared tuple": _STACK.format(types="SCOPE_NODES"),
    "union spelling": _STACK.format(types="ast.FunctionDef | ast.Lambda"),
    "recursion that skips a child": (
        "def _walk(node):\n"
        "    yield node\n"
        "    for child in ast.iter_child_nodes(node):\n"
        "        if isinstance(child, (ast.FunctionDef, ast.ClassDef)):\n"
        "            continue\n"
        "        yield from _walk(child)\n"
    ),
    "filtered extend": (
        "def _walk(fn):\n"
        "    stack = [fn]\n"
        "    while stack:\n"
        "        node = stack.pop()\n"
        "        yield node\n"
        "        stack.extend(c for c in ast.iter_child_nodes(node) if not isinstance(c, ast.FunctionDef))\n"
    ),
    "keeps the enclosing parts, then continues": (
        "def _walk(scope):\n"
        "    stack = list(scope.body)\n"
        "    while stack:\n"
        "        node = stack.pop(0)\n"
        "        yield node\n"
        "        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):\n"
        "            stack.extend(node.decorator_list)\n"
        "            continue\n"
        "        stack.extend(ast.iter_child_nodes(node))\n"
    ),
    "queued only in the else": (
        "def _walk(tree):\n"
        "    stack = [tree]\n"
        "    while stack:\n"
        "        for child in ast.iter_child_nodes(stack.pop()):\n"
        "            if isinstance(child, ast.FunctionDef):\n"
        "                yield child.name\n"
        "            else:\n"
        "                stack.append(child)\n"
    ),
    "the shared walker's own shape": (
        "def _walk(nodes, enter):\n"
        "    stack = list(nodes)\n"
        "    while stack:\n"
        "        node = stack.pop()\n"
        "        yield node\n"
        "        nested = isinstance(node, SCOPE_NODES) and not isinstance(node, enter)\n"
        "        children = enclosing_parts(node) if nested else list(ast.iter_child_nodes(node))\n"
        "        stack.extend(children[::-1])\n"
    ),
    "held in an annotated name": (
        "def _walk(scope):\n"
        "    stack = [scope]\n"
        "    while stack:\n"
        "        node = stack.pop()\n"
        "        nested: bool = isinstance(node, ast.FunctionDef)\n"
        "        if not nested:\n"
        "            stack.extend(ast.iter_child_nodes(node))\n"
    ),
    "held by a walrus in the test": (
        "def _walk(scope):\n"
        "    stack = [scope]\n"
        "    while stack:\n"
        "        node = stack.pop()\n"
        "        if not (nested := isinstance(node, ast.FunctionDef)):\n"
        "            stack.extend(ast.iter_child_nodes(node))\n"
    ),
    "non-functions first, then only the decorators": (
        "def _walk(node):\n"
        "    for child in ast.iter_child_nodes(node):\n"
        "        if not isinstance(child, ast.FunctionDef):\n"
        "            _walk(child)\n"
        "            continue\n"
        "        for decorator in child.decorator_list:\n"
        "            _walk(decorator)\n"
    ),
    "non-functions first, then only lambdas": (
        "def _walk(node):\n"
        "    for child in ast.iter_child_nodes(node):\n"
        "        if not isinstance(child, ast.FunctionDef):\n"
        "            _walk(child)\n"
        "        elif isinstance(child, ast.Lambda):\n"
        "            _walk(child)\n"
    ),
    "non-functions first, then only classes": (
        "def _walk(node):\n"
        "    for child in ast.iter_child_nodes(node):\n"
        "        if not isinstance(child, ast.FunctionDef):\n"
        "            _walk(child)\n"
        "            continue\n"
        "        if isinstance(child, ast.ClassDef):\n"
        "            _walk(child)\n"
    ),
    "non-functions first, then only a look at the children": (
        "def _walk(node):\n"
        "    for child in ast.iter_child_nodes(node):\n"
        "        if not isinstance(child, ast.FunctionDef):\n"
        "            _walk(child)\n"
        "            continue\n"
        "        yield [part for part in ast.iter_child_nodes(child)]\n"
    ),
    "a stack that enters only the root function": (
        "def _walk(root):\n"
        "    stack = [root]\n"
        "    while stack:\n"
        "        node = stack.pop()\n"
        "        if not isinstance(node, ast.FunctionDef):\n"
        "            stack.extend(ast.iter_child_nodes(node))\n"
        "            continue\n"
        "        if node is root:\n"
        "            stack.extend(ast.iter_child_nodes(node))\n"
    ),
    "statement list, skipped before yield": (
        "def _walk(body):\n"
        "    todo = list(body)\n"
        "    while todo:\n"
        "        node = todo.pop()\n"
        "        if isinstance(node, ast.AsyncFunctionDef):\n"
        "            continue\n"
        "        yield node\n"
        "        todo.extend(ast.iter_child_nodes(node))\n"
    ),
}


@pytest.mark.parametrize("source", PRIVATE_COPIES.values(), ids=PRIVATE_COPIES.keys())
def test_a_planted_private_walker_is_flagged(source: str) -> None:
    assert [name for name, _ in private_walkers(source)] == ["_walk"]


NOT_A_PRIVATE_COPY = {
    "uses the shared walker": "def _walk(fn):\n    return [n for n in scope_nodes(fn) if isinstance(n, ast.Call)]\n",
    "enclosing-name labeller": (
        "def _walk(node, name):\n"
        "    for child in ast.iter_child_nodes(node):\n"
        "        inner = child.name if isinstance(child, ast.FunctionDef) else name\n"
        "        yield child, inner\n"
        "        yield from _walk(child, inner)\n"
    ),
    "labeller that names a function, then enters it": (
        "def _walk(node, name):\n"
        "    for child in ast.iter_child_nodes(node):\n"
        "        if not isinstance(child, ast.FunctionDef):\n"
        "            _walk(child, name)\n"
        "            continue\n"
        "        _walk(child, child.name)\n"
    ),
    "labeller with an else": (
        "def _walk(node, name):\n"
        "    for child in ast.iter_child_nodes(node):\n"
        "        if not isinstance(child, ast.FunctionDef):\n"
        "            _walk(child, name)\n"
        "        else:\n"
        "            _walk(child, child.name)\n"
    ),
    "one level, no traversal": (
        "def _walk(tree):\n"
        "    return [c for c in ast.iter_child_nodes(tree) if not isinstance(c, ast.FunctionDef)]\n"
    ),
    "reasoned marker": "# scope-walk: import-time code\n" + _STACK.format(types="ast.FunctionDef"),
}


@pytest.mark.parametrize("source", NOT_A_PRIVATE_COPY.values(), ids=NOT_A_PRIVATE_COPY.keys())
def test_what_is_not_a_private_copy_is_left_alone(source: str) -> None:
    assert private_walkers(source) == []


@pytest.mark.parametrize(
    "source",
    [
        "# scope-walk:\n" + _STACK.format(types="ast.FunctionDef"),
        _STACK.format(types="ast.FunctionDef").replace("(scope):", "(scope: ast.Module):"),
    ],
    ids=["marker without a reason", "typed as a module reader"],
)
def test_the_exemptions_do_not_stretch(source: str) -> None:
    assert [name for name, _ in private_walkers(source)] == ["_walk"]


def test_the_detector_sees_the_home_so_an_empty_sweep_cannot_pass() -> None:
    """A real-code floor: the home walks in a shape the guard refuses anywhere else."""
    assert private_walkers((repo_root() / HOME).read_text(encoding="utf-8"))
