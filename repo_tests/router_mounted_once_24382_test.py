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
reference ``mount_graph`` could not resolve, a runtime-computed target outside ``app_factory``'s registry
loop, or a router with no definition found. ``router_mount_parity_test`` checks the first two for the
backend only.
"""

from __future__ import annotations

import functools
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._unconnected_app_mounts import canonical_edges

from autobot_shared.api_routing.mount_graph import APP_ROOT, MountGraph

_BACKEND = "autobot-backend"
_SLM = "autobot-slm-backend"

#: Router -> why it is still mounted twice (#24397). Shrinks only: an entry that is no longer doubled fails.
_SERVED_AT_TWO_ADDRESSES = (
    "registry and api.knowledge mount it under different prefixes; which callers use which is not yet mapped"
)
KNOWN_TWICE = {
    _BACKEND: {
        "api.knowledge_ai_stack:router": _SERVED_AT_TWO_ADDRESSES,
        "api.knowledge_debug:router": _SERVED_AT_TWO_ADDRESSES,
        "api.knowledge_maintenance:router": _SERVED_AT_TWO_ADDRESSES,
        "api.terminal_tools:router": (
            "served at /api/... by the registry and at /api/terminal/terminal/... by api.terminal; "
            "both carry the router's own gate (#15084); removing one changes served addresses"
        ),
        "services.knowledge_sync_service:router": (
            "the second mount is register_sync_service_routes(app), which nothing calls"
        ),
    },
    _SLM: {},
}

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


def unread_mounts(graph: MountGraph, edges: list[tuple[str, str, str]]) -> list[str]:
    """Every mount the count cannot pair with its twin, as the module docstring lists them."""
    stray = [f"{site} runtime-computed target" for site in graph.dynamic if not site.startswith("app_factory:")]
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
    unread = unread_mounts(graph, edges)
    assert not unread, f"{app}: mounts that were not read: {unread}"
    assert sum(mounts_per_router(edges).values()) >= _FLOORS[app]


def test_a_nested_and_a_registry_mount_are_two_24382() -> None:
    edges = [(APP_ROOT, "p", ""), ("p", "c", ""), (APP_ROOT, "c", "")]
    assert mounts_per_router(edges) == {"p": 1, "c": 2}


def test_an_unmounted_aggregate_is_not_a_second_mount_24382() -> None:
    edges = [(APP_ROOT, "c", ""), ("never_mounted", "c", "")]
    assert mounts_per_router(edges) == {"c": 1}


def test_an_unresolvable_mount_is_reported_24382(tmp_path: Path) -> None:
    planted = "app.include_router(make_router())\nfor entry in ENTRIES:\n    app.include_router(entry)\n"
    (tmp_path / "main.py").write_text(planted, encoding="utf-8")
    unread = unread_mounts(*canonical_edges(tmp_path))
    assert [line.split(" ")[0] for line in unread] == ["main:1", "main:3"], unread
