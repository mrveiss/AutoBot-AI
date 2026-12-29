# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A backend route nobody has to log in for returns no credential (#16657).

``POST /api/npu/workers/bootstrap`` had no auth dependency, its path is under an
``EXEMPT_PATHS`` prefix, and a helper it called put ``"password": <redis password>`` in the
answer. This guard fails when a route like that comes back.

**Every** open route is checked, not only those under an ``EXEMPT_PATHS`` prefix: a route
outside the list is held by service auth alone, which can be turned down by configuration, and
the list matches prefixes, so a new entry can cover routes nobody thought of.

A route is *open* when nothing it declares or calls reaches the auth vocabulary of
``router_auth_enumerator`` within its number of hops. It *returns a credential* when

* its ``response_model`` reaches a credential field (the detector of #17865, without that
  guard's waivers: those were granted to routes that know their caller), or
* its handler, or a function it uses in the same module or imports directly, writes a
  credential-named key with a computed value: ``{"password": x}`` or ``d["password"] = x``.

**Not seen:** a credential under a harmless name, one built two imports away or passed through
from a store as a whole, one passed by keyword (``Model(password=x)``, ``d.update(password=x)``) to
something other than a response model, helpers reached by a relative import or through a package's
``__init__``, and dependencies given only to ``include_router``. A constant value
(a mask, ``None``) is not a credential.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests.no_secret_in_response_model_17865_test import (
    _index,
    _is_excluded,
    _is_secret_field,
    _python_files,
    _reached_paths,
)
from repo_tests.router_auth_enumerator import ROUTE_DECORATORS, auth_vocabulary
from repo_tests.router_gate_resolution import (
    ACCESSOR_DECISION_METHODS,
    ACCESSOR_NOT_DECISION,
    MAX_DEPENDENCY_HOPS,
)

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache

_BACKEND = "autobot-backend/"
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


@dataclass(frozen=True)
class _Route:
    file: str
    line: int
    path: str
    handler: str
    names: frozenset[str]  #: what its decorator and its router mention


@dataclass
class _Module:
    """What the guard keeps of one file; the tree itself is dropped."""

    names: dict[str, set[str]] = field(default_factory=dict)  #: function -> names it mentions
    writes: dict[str, set[str]] = field(default_factory=dict)  #: function -> credential keys it writes
    imports: dict[str, tuple[str, str]] = field(default_factory=dict)  #: local name -> (file, name there)
    routes: list[_Route] = field(default_factory=list)


def _names(node: ast.AST) -> set[str]:
    found = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
    return found | {n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)}


def _is_credential_entry(key: ast.expr | None, value: ast.expr) -> bool:
    named = isinstance(key, ast.Constant) and isinstance(key.value, str) and _is_secret_field(key.value)
    return named and not isinstance(value, ast.Constant)


def _credential_writes(function: ast.AST) -> set[str]:
    """Credential-named keys *function* sets to a computed value, in a dict literal or by subscript."""
    pairs: list[tuple[ast.expr | None, ast.expr]] = []
    for node in ast.walk(function):
        if isinstance(node, ast.Dict):
            pairs += zip(node.keys, node.values)
        elif isinstance(node, ast.Assign):
            pairs += [(target.slice, node.value) for target in node.targets if isinstance(target, ast.Subscript)]
    return {key.value for key, value in pairs if _is_credential_entry(key, value)}


def _router_names(tree: ast.Module) -> dict[str, set[str]]:
    """``router`` variable -> names in its ``APIRouter(...)`` call, where router-level dependencies are."""
    return {
        target.id: _names(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
        for target in node.targets
        if isinstance(target, ast.Name) and "APIRouter" in _names(node.value.func)
    }


def _routes_of(rel: str, function: ast.AST, routers: dict[str, set[str]]) -> list[_Route]:
    routes = []
    for call in function.decorator_list:
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)):
            continue
        owner = getattr(call.func.value, "id", "")
        if call.func.attr not in ROUTE_DECORATORS or not call.args or not isinstance(call.args[0], ast.Constant):
            continue
        mentioned = frozenset(_names(call) | routers.get(owner, set()))
        routes.append(_Route(rel, call.lineno, str(call.args[0].value), function.name, mentioned))
    return routes


def _summary(rel: str, source: str) -> _Module:
    module, tree = _Module(), parse_cache.parse(source)
    routers = _router_names(tree)
    for node in ast.walk(tree):
        if isinstance(node, _FUNCTIONS):
            module.names.setdefault(node.name, set()).update(_names(node))
            module.writes.setdefault(node.name, set()).update(_credential_writes(node))
            module.routes += _routes_of(rel, node, routers)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            target = f"{_BACKEND}{node.module.replace('.', '/')}.py"
            module.imports.update({alias.asname or alias.name: (target, alias.name) for alias in node.names})
    return module


class _Backend:
    """The backend's functions and routes, and the two questions asked about a route."""

    def __init__(self, sources: dict[str, str], vocabulary: set[str]) -> None:
        self.modules = {rel: _summary(rel, source) for rel, source in sources.items()}
        self.gates = (vocabulary | ACCESSOR_DECISION_METHODS) - ACCESSOR_NOT_DECISION

    def _home(self, rel: str, name: str) -> tuple[str, str] | None:
        """Where the function *name*, as seen from *rel*, is defined."""
        module = self.modules.get(rel)
        if module is None:
            return None
        return (rel, name) if name in module.names else module.imports.get(name)

    def _reaches_gate(self, rel: str, names: frozenset[str] | set[str], hops: int) -> bool:
        if names & self.gates:
            return True
        if hops == 0:
            return False
        homes = {home for name in names if (home := self._home(rel, name))}
        return any(
            self._reaches_gate(file, self.modules[file].names[name], hops - 1)
            for file, name in homes
            if file in self.modules and name in self.modules[file].names
        )

    def is_open(self, route: _Route) -> bool:
        mentioned = route.names | self.modules[route.file].names[route.handler]
        return not self._reaches_gate(route.file, mentioned, MAX_DEPENDENCY_HOPS)

    def credential_keys(self, route: _Route) -> set[str]:
        """Credential keys written by the handler, its module's helpers, or a helper imported from one of them."""
        keys: set[str] = set()
        pending, seen = [(route.file, route.handler)], set()
        while pending:
            file, name = pending.pop()
            if (file, name) in seen or name not in getattr(self.modules.get(file), "names", {}):
                continue
            seen.add((file, name))
            keys |= self.modules[file].writes[name]
            homes = [home for used in self.modules[file].names[name] if (home := self._home(file, used))]
            pending += [home for home in homes if route.file in (file, home[0])]
        return keys

    def routes(self) -> list[_Route]:
        return [route for module in self.modules.values() for route in module.routes]


def _sources(root: Path) -> dict[str, str]:
    """Production modules of the backend; a file that cannot be read fails the guard by raising."""
    return {
        rel: (root / rel).read_text(encoding="utf-8")
        for rel in _python_files(root)
        if rel.startswith(_BACKEND) and "/tests/" not in rel and not is_test_filename(rel)
    }


@pytest.fixture(scope="module")
def backend() -> _Backend:
    root = repo_root()
    return _Backend(_sources(root), auth_vocabulary(root))


def _model_fields() -> dict[tuple[str, int], set[str]]:
    """(file, decorator line) -> credential fields its response model carries, exclusions applied."""
    index, found = _index(), {}
    for route in index.routes:
        fields = {path[-1] for path in _reached_paths(route.model, index) if not _is_excluded(path, route.excluded)}
        if fields:
            found.setdefault((route.file, route.line), set()).update(fields)
    return found


def test_the_sweep_sees_the_routes_and_the_known_open_one(backend: _Backend) -> None:
    """Reach: the backend has over two thousand routes, and the bootstrap is open by design."""
    routes = backend.routes()
    assert len(routes) > 2000, len(routes)
    bootstrap = [r for r in routes if r.handler == "worker_bootstrap"]
    assert len(bootstrap) == 1 and backend.is_open(bootstrap[0])
    paired = [r for r in routes if r.handler == "pair_worker"]
    assert len(paired) == 1 and not backend.is_open(paired[0])
    assert "password" in backend.credential_keys(paired[0]), "the pairing push is the known credential writer"
    assert not backend.gates & {"pairing_headers", "paired_device_info"}, "signing a request is not a login check"


def test_no_open_route_returns_a_credential(backend: _Backend) -> None:
    model_fields, found = _model_fields(), []
    for route in backend.routes():
        keys = backend.credential_keys(route) | model_fields.get((route.file, route.line), set())
        if keys and backend.is_open(route):
            found.append(f"{route.file}:{route.line} {route.handler} ({route.path}): {', '.join(sorted(keys))}")
    assert not found, (
        "these routes return a credential to a caller nobody identified; add an auth dependency "
        "(Depends(check_admin_permission) or Depends(get_current_user)) or drop the field:\n" + "\n".join(found)
    )


#: The defect of #16657 in small: the credential sits two same-module helpers below the handler.
_LEAK = """
from fastapi import APIRouter, Depends
from auth_middleware import check_admin_permission
from api.other import build
router = APIRouter({router})
def _redis():
    return {{"host": h, "password": {value}}}
def _response():
    return {{"redis": _redis()}}
@router.post("/bootstrap")
async def handler({signature}):
    return {body}
"""
_OTHER = 'def build():\n    out = {}\n    out["api_key"] = load()\n    return out\n'


def _planted(router: str = "", value: str = "cfg.password", signature: str = "", body: str = "_response()") -> _Backend:
    source = _LEAK.format(router=router, value=value, signature=signature, body=body)
    files = {f"{_BACKEND}api/planted.py": source, f"{_BACKEND}api/other.py": _OTHER}
    return _Backend(files, {"check_admin_permission"})


@pytest.mark.parametrize(
    ("changes", "keys", "is_open"),
    [
        ({}, {"password"}, True),
        ({"body": "build()"}, {"api_key"}, True),
        ({"value": "None"}, set(), True),
        ({"value": "'***'"}, set(), True),
        ({"signature": "_=Depends(check_admin_permission)"}, {"password"}, False),
        ({"router": "dependencies=[Depends(check_admin_permission)]"}, {"password"}, False),
    ],
)
def test_the_detector_on_planted_routes(changes: dict[str, str], keys: set[str], is_open: bool) -> None:
    planted = _planted(**changes)
    (route,) = planted.routes()
    assert (planted.credential_keys(route), planted.is_open(route)) == (keys, is_open)
