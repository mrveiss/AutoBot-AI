# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Contract tests for ``autobot_shared/ast_own_scope.py``, the one own-scope walker (#23553)."""

from __future__ import annotations

import ast

from autobot_shared.ast_own_scope import block_nodes, comprehension_target_ids, owned_nodes, scope_nodes


def _root(source: str) -> ast.AST:
    """The first statement of *source*."""
    return ast.parse(source).body[0]


def _stored(nodes) -> set[str]:
    return {n.id for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}


def _names(nodes) -> list[str]:
    return [n.id for n in nodes if isinstance(n, ast.Name)]


NESTED = """
def outer():
    a = 1
    key = lambda: (b := 2)
    class Inner:
        c = 3
    def inner():
        d = 4
"""


def test_a_lambdas_and_a_nested_classs_bindings_are_not_the_enclosing_scopes() -> None:
    assert _stored(scope_nodes(_root(NESTED))) == {"a", "key"}


def test_enter_walks_the_named_nested_scopes_and_no_others() -> None:
    root = _root(NESTED)
    assert _stored(scope_nodes(root, enter=(ast.Lambda,))) == {"a", "key", "b"}
    assert _stored(scope_nodes(root, enter=(ast.ClassDef,))) == {"a", "key", "c"}


def test_a_nested_scope_is_yielded_and_so_are_the_parts_the_enclosing_scope_evaluates() -> None:
    source = (
        "def outer():\n"
        "    @deco\n"
        "    def inner(p: note = dflt, *, q=kw) -> ret:\n"
        "        body_name\n"
        "    class C(base, metaclass=meta):\n"
        "        attr_name\n"
        "    lambda x=lam_dflt: lam_body\n"
    )
    nodes = list(scope_nodes(_root(source)))
    assert _names(nodes) == ["deco", "dflt", "kw", "note", "ret", "base", "meta", "lam_dflt"]
    assert [n.name for n in nodes if isinstance(n, (ast.FunctionDef, ast.ClassDef))] == ["inner", "C"]
    assert not [n for n in nodes if isinstance(n, ast.arg)], "a nested scope's parameters are its own"


def test_a_roots_own_scope_is_its_parameters_and_body_in_source_order_without_the_root() -> None:
    root = _root("@deco\ndef f(p: note = dflt) -> ret:\n    first\n    if second:\n        third\n    fourth\n")
    nodes = list(scope_nodes(root))
    assert root not in nodes
    assert [n.arg for n in nodes if isinstance(n, ast.arg)] == ["p"]
    assert _names(nodes) == ["first", "second", "third", "fourth"]
    assert _names(scope_nodes(_root("class C(base):\n    attr\n"))) == ["attr"]
    assert _names(scope_nodes(_root("g = lambda y: y\n").value)) == ["y"]


def test_a_module_scope_is_everything_outside_its_nested_scopes() -> None:
    module = ast.parse("x = 1\n\ndef f():\n    y = 2\n\nif x:\n    z = 3\n")
    assert _stored(scope_nodes(module)) == {"x", "z"}


def test_a_block_yields_the_statements_themselves() -> None:
    body = ast.parse("def f():\n    hidden\nshown\n").body
    nodes = list(block_nodes(body))
    assert nodes[0] is body[0] and _names(nodes) == ["shown"]


def test_comprehensions_are_entered_and_their_targets_can_be_told_apart() -> None:
    nodes = list(scope_nodes(ast.parse("out = [call(i) for i in items if (w := i)]\n")))
    local = comprehension_target_ids(nodes)
    assert _names(nodes).count("call") == 1
    assert {n.id for n in nodes if isinstance(n, ast.Name) and id(n) in local} == {"i"}
    assert _stored(n for n in nodes if id(n) not in local) == {"out", "w"}


def test_owned_nodes_leaves_each_defs_header_to_that_def() -> None:
    module = ast.parse(
        "@deco\ndef outer(p: note = dflt):\n    @inner_deco\n    def inner(q=inner_dflt):\n        deep\n    body\n"
    )
    outer = module.body[0]
    assert _names(owned_nodes(outer)) == ["deco", "dflt", "note", "body"]
    assert _names(owned_nodes(outer.body[0])) == ["inner_deco", "inner_dflt", "deep"]
    assert _names(owned_nodes(module)) == []
