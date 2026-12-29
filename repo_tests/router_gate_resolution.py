# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Does a name reach an auth primitive, and within how many hops (#15745, #16187).

Split from ``router_auth_enumerator.py`` (#20820), which classifies the routers
with what is resolved here.
"""

from __future__ import annotations

import ast
from pathlib import Path

from tools.lint import _parse_cache as parse_cache

BACKEND = "autobot-backend"

#: Parsed modules, keyed on resolved path. Chain resolution revisits the same
#: dependency modules for many routers -- `dependencies.py` alone is reached from
#: most of `api/user_management/*` -- so without this the sweep re-parses the same
#: files dozens of times.
#:
#: Measured before adding it: 21.7s for one `enumerate_routers`, and SIX tests call
#: it, which is 130s of identical work against a 128s pre-push budget. The guard
#: was not slow because it does a lot; it was slow because it did the same thing
#: repeatedly (#16182, #16187).
_PARSED: dict[str, ast.Module | None] = {}


def _parse_cached(path: Path) -> ast.Module | None:
    """Parse *path* once per process, returning None if it cannot be read."""
    key = str(path.resolve())
    if key not in _PARSED:
        try:
            _PARSED[key] = parse_cache.parse(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, SyntaxError):
            _PARSED[key] = None
    return _PARSED[key]


def _calls_named(node: ast.AST, vocabulary: set[str]) -> set[str]:
    """Auth names invoked anywhere under *node*, however they are spelled.

    Covers `X(...)`, `Depends(X)`, `await X(...)` and `mod.X(...)` alike --
    the mechanism differs but the question here is only "is this name reached".
    """
    hit = set()
    for inner in ast.walk(node):
        if isinstance(inner, ast.Name) and inner.id in vocabulary:
            hit.add(inner.id)
        elif isinstance(inner, ast.Attribute):
            if inner.attr in vocabulary or inner.attr in ACCESSOR_DECISION_METHODS:
                hit.add(inner.attr)
    return hit - ACCESSOR_NOT_DECISION


#: MATCHED BY NAME ONLY: `_calls_named` reads `Attribute.attr` without resolving
#: what object it hangs off. Safe today -- each name has exactly one definition in
#: the tree, all in `auth_middleware.py`. It begins producing FALSE GATED, the
#: direction that hides a hole, the day an unrelated class defines one of these.
#: Fix that by resolving the base object, not by dropping the name: the name is
#: what makes `check_admin_permission` resolvable at all.
ACCESSOR_DECISION_METHODS: frozenset[str] = frozenset(
    {"get_user_from_request", "check_file_permissions", "verify_jwt_token", "_extract_user_from_device_jwt"}
)

#: Auth-module names that FETCH something rather than DECIDE anything. Reaching
#: one of these does not make a function a gate.
#:
#: `api/jwks.py:_build_jwks` calls `get_auth_middleware()` to obtain the signing
#: key and publishes a public key set -- it authenticates nobody. One-hop
#: resolution without this exclusion reported `api.jwks` GATED, which is the
#: dangerous direction: a false GATED hides a hole, where a false UNGATED only
#: wastes an investigation.
#:
#: Measured before excluding: `_check_admin` reaches
#: {get_auth_middleware, is_admin_role} and stays a gate on `is_admin_role`;
#: `_build_jwks` reaches {get_auth_middleware} alone and correctly stops being one.
ACCESSOR_NOT_DECISION: frozenset[str] = frozenset({"get_auth_middleware"})


def _local_gates(tree: ast.Module, vocabulary: set[str]) -> set[str]:
    """Names defined IN THIS MODULE whose body reaches a known auth primitive.

    The vocabulary is derived from what auth-ish MODULES export, which misses a
    gate defined where it is used. Deriving by import path cannot see that, and
    the first version of this module reported such a file UNGATED (api/service_messages.py,
    before #18688) -- a FALSE finding published against a real security surface.

    One hop only, and deliberately: a dependency whose own body calls a
    vocabulary name is a gate. A dependency two modules away is not resolved
    here, and that limit is stated rather than left to be discovered.
    """
    gates = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if _calls_named(node, vocabulary):
            gates.add(node.name)
    return gates


#: How many dependency hops resolution follows, and why the number is declared
#: rather than merely chosen.
#:
#: The sweep has been wrong THREE times in the same direction, each time because a
#: gate sat further away than the resolver reached:
#:
#:   0 hops  api/service_messages.py           `_check_admin` defined locally
#:   1 hop   api/user_provider_credentials.py  imported from a non-auth path
#:   2 hops  api/user_management/users.py      route -> get_user_service
#:                                                   -> get_tenant_context
#:                                                   -> get_current_user
#:
#: The first two were caught in review; the third by following up on that fix. So
#: the lesson is not "the number should be bigger" -- it is that an UNGATED verdict
#: must SAY what its reach was, or it reads as a fact about the tree rather than a
#: fact about the sweep. `Verdict.depth_limit` carries it into every report (#16187).
MAX_DEPENDENCY_HOPS = 3


def _resolve_gate_chain(
    name: str,
    module: str | None,
    root: Path,
    vocabulary: set[str],
    seen: set[tuple[str, str]],
    depth: int,
) -> bool:
    """Whether *name* reaches an auth primitive within the remaining depth.

    Follows `Depends(X)` from a route into X's own signature and body, then into
    whatever X depends on, to `MAX_DEPENDENCY_HOPS`.

    `seen` is a cycle guard, and it is not optional: dependency graphs here are
    recursive in practice, and an unbounded walk would HANG the guard rather than
    fail it -- a guard that never returns is worse than one that returns wrong,
    because nothing reports it.
    """
    if depth <= 0:
        return False
    key = (module or "", name)
    if key in seen:
        return False
    seen.add(key)

    candidates: list[Path] = []
    if module:
        candidate = root / BACKEND / (module.replace(".", "/") + ".py")
        if candidate.is_file():
            candidates.append(candidate)

    for path in candidates:
        tree = _parse_cached(path)
        if tree is None:
            continue
        imports = {
            alias.asname or alias.name: node.module
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module
            for alias in node.names
        }
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or node.name != name:
                continue
            reached = _calls_named(node, vocabulary)
            if reached:
                return True
            # Not a gate itself -- follow what IT depends on, one level further.
            for referenced in _depends_names(node):
                if _resolve_gate_chain(referenced, imports.get(referenced, module), root, vocabulary, seen, depth - 1):
                    return True
    return False


def _depends_names(node: ast.AST) -> set[str]:
    """Names appearing inside a `Depends(...)` anywhere under *node*."""
    found = set()
    for inner in ast.walk(node):
        if not isinstance(inner, ast.Call):
            continue
        if (getattr(inner.func, "id", "") or getattr(inner.func, "attr", "")) != "Depends":
            continue
        for arg in inner.args:
            ident = getattr(arg, "id", "") or getattr(arg, "attr", "")
            if ident:
                found.add(ident)
    return found


def _imported_gates(tree: ast.Module, root: Path, vocabulary: set[str]) -> set[str]:
    """Names this module imports that reach a primitive within MAX_DEPENDENCY_HOPS.

    `api/user_provider_credentials.py` gates on `get_current_user_id`, imported
    from `api.user_management.dependencies` -- a path containing none of
    auth/security/permission/rbac, so path-based derivation never saw it.

    `api/user_management/users.py` needs TWO hops: the route depends on
    `get_user_service`, which depends on `get_tenant_context`, which depends on
    `get_current_user`. One-hop resolution reported it ungated, and it is not.
    """
    gates = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or not node.module:
            continue
        for alias in node.names:
            name = alias.asname or alias.name
            if _resolve_gate_chain(name, node.module, root, vocabulary, set(), MAX_DEPENDENCY_HOPS):
                gates.add(name)
    return gates
