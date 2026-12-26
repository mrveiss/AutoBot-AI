# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# repo_tests/route_dict_without_response_model_17775_test.py
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A route that returns a dict literal declares what that dict is (#17775).

Without a ``response_model`` the generated contract says ``unknown``, the frontend writes the
shape by hand, and nothing can tell it when the hand-written shape is wrong. The routes that
already did this are frozen in the baseline, which only shrinks.

What this cannot see, stated so that a pass is read correctly: a dict that is built first and
returned by name, a dict returned by a helper the route calls, a route registered without a
decorator (``add_api_route``), and a route whose path is not a literal that starts with ``/`` or
is empty. A route annotated to return a named type is typed by that annotation and is not listed.
"""

from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._reach import declare
from repo_tests._route_dict_baseline_17775 import BASELINE

from autobot_shared.ast_own_scope import scope_nodes
from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_ROOTS = ("autobot-backend", "autobot-slm-backend", "autobot_shared")
_VERBS = frozenset({"get", "post", "put", "patch", "delete", "api_route"})
_UNTYPED = frozenset({"dict", "Dict", "Any", "Mapping", "object"})


def _is_source(rel: str) -> bool:
    return rel.endswith(".py") and not is_test_filename(rel, include_js=False) and "/tests/" not in rel


def _tracked_python(root: Path) -> list[str]:
    try:
        return [rel for rel in tracked_paths(root, *_ROOTS) if rel.endswith(".py")]
    except EmptyEnumeration:
        return []


def _source_population(root: Path) -> list[str]:
    return [rel for rel in _tracked_python(root) if _is_source(rel)]


#: About half of the tracked ``.py`` under the three roots is non-test source.
REACH = declare(
    "route-dict-without-response-model-17775",
    discover=_source_population,
    reference=lambda root: len(_tracked_python(root)),
    min_fraction=0.4,
    what="non-test python source",
    roots=_ROOTS,
)


def _route_decorators(function: ast.AST) -> list[ast.Call]:
    found = []
    for node in function.decorator_list:
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _VERBS):
            continue
        path = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "path"), None)
        if isinstance(path, ast.JoinedStr) or (isinstance(path, ast.Constant) and str(path.value)[:1] in ("", "/")):
            found.append(node)
    return found


def _typed_by_annotation(function: ast.AST) -> bool:
    if function.returns is None:
        return False
    nodes = list(ast.walk(function.returns))
    names = {node.id for node in nodes if isinstance(node, ast.Name)}
    names |= {node.attr for node in nodes if isinstance(node, ast.Attribute)}  # ``typing.Dict`` is ``Dict``
    return bool(names) and not names & _UNTYPED


def _is_typed(decorator: ast.Call, function: ast.AST) -> bool:
    """Whether the one route *decorator* registers has a response model.

    A stated ``response_model`` decides, ``None`` included: it turns off reading the return annotation.
    """
    for keyword in decorator.keywords:
        if keyword.arg == "response_model":
            return not (isinstance(keyword.value, ast.Constant) and keyword.value.value is None)
    return _typed_by_annotation(function)


def untyped_dict_routes(source: str) -> list[str]:
    """Names of the route functions in *source* that return a dict literal nothing types."""
    found = []
    for node in ast.walk(parse_cache.parse(source)):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if all(_is_typed(decorator, node) for decorator in _route_decorators(node)):
            continue  # a plain function has no decorator, and so is left out too
        if any(isinstance(n, ast.Return) and isinstance(n.value, ast.Dict) for n in scope_nodes(node)):
            found.append(node.name)
    return found


def _current() -> Counter:
    root = repo_root()
    found: Counter = Counter()
    for rel in REACH.population(root):
        source = (root / rel).read_text(encoding="utf-8")
        found.update(f"{rel}::{name}" for name in untyped_dict_routes(source))
    return found


def test_no_new_route_returns_a_dict_without_a_response_model():
    new = sorted((_current() - Counter(BASELINE)).elements())
    assert not new, "Declare a response_model on these routes:\n" + "\n".join(new)


def test_the_baseline_holds_only_routes_that_are_still_untyped():
    gone = sorted((Counter(BASELINE) - _current()).elements())
    assert not gone, "Remove these from the baseline:\n" + "\n".join(gone)


@pytest.mark.parametrize(
    "source",
    [
        '@router.post("/x")\ndef f():\n    return {"a": 1}\n',
        '@router.get("")\nasync def f() -> dict:\n    if a:\n        return {"a": 1}\n    return other\n',
        '@router.put("/x", response_model=None)\ndef f() -> Dict[str, Any]:\n    return {}\n',
        '@app.api_route(path=f"{P}/x")\ndef f():\n    return {}\n',
        '@router.get("/typed", response_model=Out)\n@router.get("/untyped")\ndef f():\n    return {}\n',
        '@router.get("/x", response_model=None)\ndef f() -> Out:\n    return {}\n',
        '@router.get("/x")\ndef f() -> typing.Dict[str, str]:\n    return {}\n',
        '@router.get("/x")\ndef f() -> t.Mapping[str, int]:\n    return {}\n',
        '@router.get("/x")\ndef f() -> typing.Any:\n    return {}\n',
    ],
)
def test_an_untyped_dict_route_is_seen(source):
    assert untyped_dict_routes(source) == ["f"]


@pytest.mark.parametrize(
    "source",
    [
        '@router.post("/x", response_model=Out)\ndef f():\n    return {"a": 1}\n',
        '@router.post("/x")\ndef f() -> Out:\n    return {"a": 1}\n',
        '@router.post("/x")\ndef f() -> schemas.Out:\n    return {"a": 1}\n',
        '@router.post("/x")\ndef f():\n    def inner():\n        return {}\n    return inner()\n',
        '@cache.get("key")\ndef f():\n    return {}\n',
        "def f():\n    return {}\n",
    ],
)
def test_a_typed_route_and_a_plain_function_are_not_listed(source):
    assert untyped_dict_routes(source) == []
