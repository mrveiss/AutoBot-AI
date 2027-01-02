# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No router of either program is mounted twice, by the registry or by ``include_router`` (#24382).

Four analytics routers were included by ``api.analytics`` and mounted again by the registry, so each route
answered on two addresses. The duplicate-route guard (#16908) cannot see that: the two paths differ.

Read from source through ``mount_graph``. A mount counts only when its parent is itself reachable from the
app root, so an aggregating router that nothing mounts is not a second mount. A router below a doubled
parent is not listed: the parent is the defect.

A mount the count cannot pair with its twin fails ``test_every_mount_was_read_24382``, for both programs: a
reference ``mount_graph`` could not resolve, a runtime-computed target outside ``app_factory``'s two registry
loops, or a router with no definition found. ``router_mount_parity_test`` checks the first two for the
backend only.

Not seen: two functions of one module that import different routers under one name are read as one binding, and
a mount on a parent that has no definition is not reached from the app root.
"""

from __future__ import annotations

import ast
import functools
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._unconnected_app_mounts import canonical_edges

from autobot_shared.api_routing.mount_graph import APP_ROOT, MountGraph
from tools.lint._parse_cache import parse

_BACKEND = "autobot-backend"
_SLM = "autobot-slm-backend"

#: Router -> why it is still mounted twice. Empty since #24397. Shrinks only: an entry no longer doubled fails.
KNOWN_TWICE: dict[str, dict[str, str]] = {_BACKEND: {}, _SLM: {}}

#: The lists ``app_factory`` mounts in one loop each; their routers are counted from the registry's own entries.
_REGISTRY_LISTS = ("core_routers", "optional_routers")

#: Mounts reachable from the app root, below which the reader has stopped reading the program.
_FLOORS = {_BACKEND: 300, _SLM: 55}


def mounts_per_router(edges: list[tuple[str, str, str]]) -> dict[str, int]:
    """``router -> mounts whose parent the app root reaches``, for every router it reaches."""
    children: dict[str, list[str]] = {}
    for parent, child, _prefix in edges:
        children.setdefault(parent, []).append(child)
    counts: dict[str, int] = {}
    pending, seen = [APP_ROOT], {APP_ROOT}
    while pending:
        for child in children.get(pending.pop(), ()):
            counts[child] = counts.get(child, 0) + 1
            if child not in seen:
                seen.add(child)
                pending.append(child)
    return counts


def registry_loop_sites(app_dir: Path) -> set[str]:
    """``app_factory:<line>`` of the first mount in the first loop over each registry list; no other is exempt."""
    factory = app_dir / "app_factory.py"
    if not factory.is_file():
        return set()
    sites: dict[str, str] = {}
    for loop in ast.walk(parse(factory.read_text(encoding="utf-8"))):
        if not isinstance(loop, ast.For) or not isinstance(loop.iter, ast.Name) or loop.iter.id not in _REGISTRY_LISTS:
            continue
        for call in ast.walk(loop):
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute):
                if call.func.attr == "include_router":
                    sites.setdefault(loop.iter.id, f"app_factory:{call.lineno}")
    return set(sites.values())


def unread_mounts(graph: MountGraph, edges: list[tuple[str, str, str]], registry_loops: set[str]) -> list[str]:
    """Every mount the count cannot pair with its twin, as the module docstring lists them."""
    stray = [f"{site} runtime-computed target" for site in graph.dynamic if site not in registry_loops]
    undefined = {f"{child} has no definition" for _parent, child, _prefix in edges if child not in graph.routers}
    return sorted([*graph.unresolved, *stray, *undefined])


@functools.lru_cache(maxsize=2)
def _read(app: str) -> tuple[MountGraph, list[tuple[str, str, str]]]:
    return canonical_edges(repo_root() / app)


def _twice(app: str) -> set[str]:
    return {router for router, count in mounts_per_router(_read(app)[1]).items() if count > 1}


@pytest.mark.parametrize("app", [_BACKEND, _SLM])
def test_no_router_is_mounted_twice_24382(app: str) -> None:
    new = sorted(_twice(app) - set(KNOWN_TWICE[app]))
    assert not new, f"{app}: mounted more than once, so its routes answer on two addresses: {new}"


@pytest.mark.parametrize("app", [_BACKEND, _SLM])
def test_the_known_list_only_holds_what_is_still_doubled_24382(app: str) -> None:
    gone = sorted(set(KNOWN_TWICE[app]) - _twice(app))
    assert not gone, f"{app}: no longer mounted twice, remove from KNOWN_TWICE: {gone}"


@pytest.mark.parametrize("app", [_BACKEND, _SLM])
def test_every_mount_was_read_24382(app: str) -> None:
    graph, edges = _read(app)
    unread = unread_mounts(graph, edges, registry_loop_sites(repo_root() / app))
    assert not unread, f"{app}: mounts that were not read: {unread}"
    assert sum(mounts_per_router(edges).values()) >= _FLOORS[app]


def test_knowledge_maintenance_is_mounted_by_the_core_registry_24397() -> None:
    """A feature registry swallows a failed import; the core registry stops the start, as api.knowledge's
    unguarded import of this router did."""
    registry = "initialization.router_registry.core_routers:"
    sites = [edge.site for edge in _read(_BACKEND)[0].edges if edge.child == "api.knowledge_maintenance:router"]
    assert len(sites) == 1 and sites[0].startswith(registry), sites


def test_a_nested_and_a_registry_mount_are_two_24382() -> None:
    edges = [(APP_ROOT, "p", ""), ("p", "c", ""), (APP_ROOT, "c", "")]
    assert mounts_per_router(edges) == {"p": 1, "c": 2}


def test_an_unmounted_aggregate_is_not_a_second_mount_24382() -> None:
    edges = [(APP_ROOT, "c", ""), ("never_mounted", "c", "")]
    assert mounts_per_router(edges) == {"c": 1}


def test_an_unresolvable_mount_is_reported_24382(tmp_path: Path) -> None:
    planted = "app.include_router(make_router())\nfor entry in ENTRIES:\n    app.include_router(entry)\n"
    (tmp_path / "main.py").write_text(planted, encoding="utf-8")
    unread = unread_mounts(*canonical_edges(tmp_path), registry_loop_sites(tmp_path))
    assert [line.split(" ")[0] for line in unread] == ["main:1", "main:3"], unread


def test_a_direct_and_a_keyword_mount_are_counted_24382(tmp_path: Path) -> None:
    (tmp_path / "service.py").write_text(
        "from fastapi import APIRouter\nrouter = APIRouter()\n\n\n"
        "def register(app):\n    app.include_router(router=router, prefix='/second')\n",
        encoding="utf-8",
    )
    planted = "from service import router\napp.include_router(router, prefix='/first')\n"
    (tmp_path / "main.py").write_text(planted, encoding="utf-8")
    graph, edges = canonical_edges(tmp_path)
    assert mounts_per_router(edges) == {"service:router": 2}
    assert not unread_mounts(graph, edges, set())


def test_only_the_two_registry_loops_are_exempt_24382(tmp_path: Path) -> None:
    loops = [f"for router in {name}:\n    app.include_router(router)\n" for name in _REGISTRY_LISTS]
    planted = "".join([*loops, "for router in core_routers:\n    app.include_router(router, prefix='/legacy')\n"])
    (tmp_path / "app_factory.py").write_text(planted, encoding="utf-8")
    assert registry_loop_sites(tmp_path) == {"app_factory:2", "app_factory:4"}
    unread = unread_mounts(*canonical_edges(tmp_path), registry_loop_sites(tmp_path))
    assert unread == ["app_factory:6 runtime-computed target"]
