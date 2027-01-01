# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which main-backend routes refuse everyone but an administrator (#17812).

The paths come from the generated client types, because those are the full paths the frontend calls; the gate comes
from the route's handler, found by the operation id (``<function>_<path>_<verb>``) and read from its syntax tree.

Only a dependency named in ``ADMIN_GATES`` counts. The list is written out instead of matched on the word "admin":
``provider_caller_is_admin`` runs the same check and returns False instead of refusing, so its routes stay open to
everybody. ``platform_surface_in_user_app_17812_test`` fails when a name on the list gates no route any more.
"""

from __future__ import annotations

import ast
import re
from collections import defaultdict
from typing import NamedTuple

from repo_tests._unconnected_common import Tree

from tools.lint._parse_cache import parse

GENERATED_TYPES = "autobot-frontend/src/types/generated/api.ts"
_BACKEND = "autobot-backend"

#: Dependencies that answer 403 to a caller who is not an administrator.
ADMIN_GATES = frozenset(
    {
        "HUMAN_ADMIN_DEPENDENCIES",
        "_require_superadmin",
        "check_admin_mcp_tool_permission",
        "check_admin_permission",
        "require_admin_role",
        "require_platform_admin",
        "require_settings_admin",
    }
)
_VERBS = frozenset({"get", "post", "put", "patch", "delete", "head", "options"})
#: Stands for a call whose verb the reader could not see.
ANY_VERB = "*"
_PATH_BLOCK = re.compile(r'^    "(/[^"]*)": \{\n(.*?)^    \};', re.MULTILINE | re.DOTALL)
_OPERATION = re.compile(r'^        (\w+): operations\["([^"]+)"\]', re.MULTILINE)
_PARAMETER = re.compile(r"\$?\{[^}]*\}")
#: ``/runs${query ? `?${query}` : ''}``: a condition glued to a segment adds a query string, never a path.
_QUERY_SUFFIX = re.compile(r"(?<=[^/])\$\{[^}]*\?.*$", re.DOTALL)


class Handler(NamedTuple):
    """One decorated route function: the path in its decorator and every name its dependencies mention."""

    path: str
    gates: frozenset[str]


def _one_parameter_form(path: str) -> str:
    return _PARAMETER.sub("{}", _QUERY_SUFFIX.sub("", path)).split("?")[0].rstrip("/") or "/"


def _names(node: ast.AST) -> set[str]:
    return {
        getattr(n, "id", getattr(n, "attr", "")) for n in ast.walk(node) if isinstance(n, (ast.Name, ast.Attribute))
    }


def _assignments(module: ast.Module) -> dict[str, ast.expr]:
    """``{name: value}`` of every plain module-level assignment, annotated or not."""
    found = {}
    for node in module.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                if isinstance(target, ast.Name):
                    found[target.id] = node.value
    return found


def _declared_dependencies(call: ast.Call) -> set[str]:
    return set().union(*(_names(kw.value) for kw in call.keywords if kw.arg == "dependencies"))


def _injected(function: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Names inside ``Depends(...)`` and ``Security(...)`` of the signature, as a default or in an annotation."""
    spec = function.args
    places = [*spec.defaults, *(d for d in spec.kw_defaults if d)]
    places += [a.annotation for a in [*spec.args, *spec.kwonlyargs] if a.annotation is not None]
    calls = [n for place in places for n in ast.walk(place) if isinstance(n, ast.Call)]
    return set().union(*(_names(c) for c in calls if _names(c.func) & {"Depends", "Security"}))


def _option(call: ast.Call, name: str) -> str:
    """The text the decorator *call* gives for keyword *name*, or an empty string."""
    values = (kw.value for kw in call.keywords if kw.arg == name)
    return next((v.value for v in values if isinstance(v, ast.Constant) and isinstance(v.value, str)), "")


def _route_path(call: ast.Call) -> str:
    first = call.args[0] if call.args else None
    return first.value if isinstance(first, ast.Constant) and isinstance(first.value, str) else _option(call, "path")


def _route_verbs(call: ast.expr) -> list[str]:
    """The HTTP verbs a decorator registers; empty for a decorator that registers no route."""
    method = getattr(call.func, "attr", "") if isinstance(call, ast.Call) else ""
    if method == "api_route":
        listed = (n for kw in call.keywords if kw.arg == "methods" for n in ast.walk(kw.value))
        return [n.value for n in listed if isinstance(n, ast.Constant)]
    return [method.upper()] if method in _VERBS else []


def _handlers_in(source: str) -> list[tuple[str, str, Handler]]:
    """``(operation name, VERB, Handler)`` for each route decorator of one module.

    The name is what the operation id starts with: the route's own ``operation_id`` or ``name``, else the function.
    """
    module = parse(source)
    assigned = _assignments(module)
    # Names a module-level value mentions, so that ``_ADMIN = [Depends(check_admin_permission)]`` is followed.
    constants = {name: _names(value) for name, value in assigned.items()}
    routers = {
        name: _declared_dependencies(value)
        for name, value in assigned.items()
        if isinstance(value, ast.Call) and "APIRouter" in _names(value.func)
    }
    found = []
    for function in ast.walk(module):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for call in function.decorator_list:
            verbs = _route_verbs(call)
            if not verbs:
                continue
            names = _injected(function) | _declared_dependencies(call)
            names |= routers.get(getattr(call.func.value, "id", ""), set())
            names |= set().union(*(constants.get(name, set()) for name in names))
            operation = _option(call, "operation_id") or _option(call, "name") or function.name
            found += [(operation, verb, Handler(_route_path(call), frozenset(names))) for verb in verbs]
    return found


class AdminGates:
    """``requires_admin(verb, path)`` over every route the generated client types list."""

    def __init__(self, tree: Tree) -> None:
        handlers: dict[tuple[str, str], list[Handler]] = defaultdict(list)
        for rel in tree.select(".py", under=(_BACKEND,)):
            source = tree.text(rel)
            if "router" in source or "@app." in source:
                for name, verb, handler in _handlers_in(source):
                    handlers[name, verb].append(handler)
        self.names_in_use: set[str] = set()
        self.verdicts: dict[tuple[str, str], bool] = {}
        for (verb, path), operation in _operations(tree).items():
            self._judge(verb, path, operation, handlers)
        self._by_shape: dict[tuple[str, int], list[str]] = defaultdict(list)
        for verb, path in self.verdicts:
            self._by_shape[verb, path.count("/")].append(path)

    def _judge(self, verb: str, path: str, operation: str, handlers: dict[tuple[str, str], list[Handler]]) -> None:
        suffix = f"{re.sub(r'[^A-Za-z0-9_]', '_', path)}_{verb.lower()}"
        wanted = _one_parameter_form(path)
        named = handlers.get((operation.removesuffix(suffix), verb), [])
        candidates = [h for h in named if wanted.endswith(_one_parameter_form(h.path).rstrip("/"))]
        if not candidates:
            return
        closest = max(len(h.path) for h in candidates)
        gates = [h.gates & ADMIN_GATES for h in candidates if len(h.path) == closest]
        self.names_in_use |= set().union(*gates)
        # Two paths that differ only in a parameter's name are one shape to a caller: open if either is.
        self.verdicts[verb, wanted] = all(gates) and self.verdicts.get((verb, wanted), True)

    def requires_admin(self, verb: str, path: str) -> bool | None:
        """Whether the route refuses an ordinary user; ``None`` when no known route answers *verb* *path*.

        With ``ANY_VERB`` the path is refused only when it is refused for every verb it has.
        """
        if verb == ANY_VERB:
            per_verb = {self.requires_admin(known.upper(), path) for known in _VERBS} - {None}
            return all(per_verb) if per_verb else None
        wanted = _one_parameter_form(path)
        if (verb, wanted) in self.verdicts:
            return self.verdicts[verb, wanted]
        segments = wanted.split("/")
        answers = [
            self.verdicts[verb, known]
            for known in self._by_shape[verb, wanted.count("/")]
            if all(a == b or "{}" in a or "{}" in b for a, b in zip(segments, known.split("/")))
        ]
        return all(answers) if answers else None


def _operations(tree: Tree) -> dict[tuple[str, str], str]:
    """``{(VERB, path): operation id}`` of the generated client types; empty when the file is not there."""
    if GENERATED_TYPES not in tree.paths:
        return {}
    paths = tree.text(GENERATED_TYPES).partition("export interface operations")[0]
    return {
        (verb.upper(), block.group(1)): operation
        for block in _PATH_BLOCK.finditer(paths)
        for verb, operation in _OPERATION.findall(block.group(2))
    }
