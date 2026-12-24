# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every reader of a firewall verdict's ``.blocked`` reads ``.escalated`` in the same condition (#17820).

An escalated verdict has ``blocked=False``, so a caller testing ``blocked`` alone carries on with content
the firewall withheld. Consumers are found by what the code does: a value returned by the firewall's
``inspect`` (or by a function annotated ``-> FirewallVerdict``), or a parameter annotated ``FirewallVerdict``.
Other result types with a ``.blocked`` attribute are not verdicts and are not matched.

Not followed: a verdict handed to an unannotated parameter, kept in a container, or read with ``getattr``.
"""

from __future__ import annotations

import ast
import functools
from pathlib import Path
from typing import Iterator

import pytest
from repo_tests._paths import repo_root

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import tracked_paths

_ROOTS = ("autobot-backend", "autobot-slm-backend", "autobot_shared")
_FIREWALL_MODULE = "autobot-backend/security/content_firewall.py"
_CONSTRUCTORS = frozenset({"get_content_firewall", "ContentFirewall"})
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
#: Consumers outside the firewall module when the guard landed; fewer means the scan lost sight of them.
_MIN_CONSUMERS = 8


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


def _returns_verdict(node: ast.AST, handles: set[str], producers: set[str]) -> bool:
    node = node.value if isinstance(node, ast.Await) else node
    if not isinstance(node, ast.Call):
        return False
    if _call_name(node) in producers:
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


def scan(source: str, producers: set[str]) -> tuple[set[str], set[tuple[str, int]]]:
    """``(consumers, violations)``: scopes reading a verdict's ``.blocked``, and those without ``.escalated``."""
    tree = parse_cache.parse(source)
    handles = _firewall_handles(tree)
    scopes = [("<module>", _own_nodes(tree), [])]
    scopes += [(f.name, list(ast.walk(f)), ast.walk(f.args)) for f in ast.walk(tree) if isinstance(f, _FUNCTIONS)]
    consumers: set[str] = set()
    violations: set[tuple[str, int]] = set()
    for scope, nodes, params in scopes:
        verdicts = {n for n, value in _assignments(nodes) if _returns_verdict(value, handles, producers)}
        verdicts |= {a.arg for a in params if isinstance(a, ast.arg) and _annotated(a.annotation, "FirewallVerdict")}
        covered = _covered(nodes)
        for node in nodes:
            if not (isinstance(node, ast.Attribute) and node.attr == "blocked"):
                continue
            if _dotted(node.value) in verdicts or _returns_verdict(node.value, handles, producers):
                consumers.add(scope)
                if id(node) not in covered:
                    violations.add((scope, node.lineno))
    return consumers, violations


@functools.lru_cache(maxsize=1)
def _tree_scan() -> tuple[tuple[str, ...], tuple[str, ...]]:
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
    markers = {"FirewallVerdict", "ContentSource", "content_firewall", *producers}
    consumers, violations = [], []
    for rel, source in sources.items():
        if any(marker in source for marker in markers):
            found, bad = scan(source, producers)
            consumers += [f"{rel}::{name}" for name in found]
            violations += [f"{rel}:{line} ({name})" for name, line in bad]
    return tuple(sorted(consumers)), tuple(sorted(violations))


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


def test_another_result_type_with_a_blocked_attribute_is_not_a_verdict() -> None:
    assert scan("def f(t):\n    r = pipeline.inspect(t)\n    return r.blocked\n", set()) == (set(), set())


def test_the_firewall_module_declares_the_shared_inspection_function() -> None:
    source = (repo_root() / _FIREWALL_MODULE).read_text(encoding="utf-8")
    assert "inspect_rag_context" in verdict_functions(source)


def test_the_scan_sees_the_real_consumers() -> None:
    consumers, _ = _tree_scan()
    outside = [c for c in consumers if not c.startswith(_FIREWALL_MODULE)]
    assert len(outside) >= _MIN_CONSUMERS, f"#17820: found only {outside}"


def test_no_consumer_reads_blocked_without_escalated() -> None:
    _, violations = _tree_scan()
    assert not violations, (
        f"#17820: {list(violations)} read a firewall verdict's `.blocked` without `.escalated` in the same "
        "condition; an escalated verdict has blocked=False, so withheld content would be used."
    )
