# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A module registers its routes on a router of its own (#22134).

A module split out of a larger one can import the parent's router and decorate its handlers with it, or own a
router that the parent takes in with ``include_router``. The second form is the one in use: the routes exist
because the parent names the child, not because something happened to import the child in time. This keeps the
first form from coming back.

What this cannot see, stated so that a pass is read correctly: a router reached through a module attribute
(``parent.router.get``), one handed over as an argument, a borrowed router that was given another local name
(``mine = router``), and a route registered with ``add_api_route``.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_ROOTS = ("autobot-backend", "autobot-slm-backend", "autobot_shared")
_VERBS = frozenset({"get", "post", "put", "patch", "delete", "head", "options", "api_route", "websocket"})


def _is_source(rel: str) -> bool:
    return not is_test_filename(rel, include_js=False) and "/tests/" not in rel


def _tracked_python(root: Path) -> list[str]:
    try:
        return [rel for rel in tracked_paths(root, *_ROOTS) if rel.endswith(".py")]
    except EmptyEnumeration:
        return []


def _source_population(root: Path) -> list[str]:
    return [rel for rel in _tracked_python(root) if _is_source(rel)]


#: About half of the tracked ``.py`` under the three roots is non-test source.
REACH = declare(
    "routes-on-own-router-22134",
    discover=_source_population,
    reference=lambda root: len(_tracked_python(root)),
    min_fraction=0.4,
    what="non-test python source",
    roots=_ROOTS,
)


def _imported_names(tree: ast.AST) -> set[str]:
    return {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }


def _route_owner(decorator: ast.expr) -> str | None:
    """``router`` for ``@router.get("/x")``; None for anything that is not a route decorator on a plain name."""
    if not (isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute)):
        return None
    owner = decorator.func.value
    return owner.id if decorator.func.attr in _VERBS and isinstance(owner, ast.Name) else None


def route_owners(source: str) -> list[tuple[int, str, bool]]:
    """``(line, router name, imported from another module)`` of every route decorator in *source*."""
    tree = parse_cache.parse(source)
    imported = _imported_names(tree)
    return [
        (function.lineno, owner, owner in imported)
        for function in ast.walk(tree)
        if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef))
        for owner in map(_route_owner, function.decorator_list)
        if owner is not None
    ]


def test_no_route_is_registered_on_another_modules_router():
    root = repo_root()
    routes = [
        (rel, *found)
        for rel in REACH.population(root)
        for found in route_owners((root / rel).read_text(encoding="utf-8"))
    ]
    assert routes, "no route decorator was found at all, so this says nothing"
    borrowed = [f"{rel}:{line} @{owner}" for rel, line, owner, imported in routes if imported]
    assert not borrowed, "Give the module its own APIRouter and include it from the parent:\n" + "\n".join(borrowed)


@pytest.mark.parametrize(
    ("source", "imported"),
    [
        ("from api.parent import router\n\n@router.get('/x')\nasync def x(): ...\n", True),
        ("from api.parent import router as parent\n\n@parent.websocket('/x')\nasync def x(): ...\n", True),
        ("from fastapi import APIRouter\nrouter = APIRouter()\n\n@router.get('/x')\ndef x(): ...\n", False),
    ],
)
def test_a_borrowed_router_is_told_from_an_own_one(source, imported):
    assert [found[2] for found in route_owners(source)] == [imported]


def test_a_decorator_that_is_no_route_is_left_out():
    assert route_owners("from tools import cache\n\n@cache.memoize('/x')\ndef x(): ...\n") == []
