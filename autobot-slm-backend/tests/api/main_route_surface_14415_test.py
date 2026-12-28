# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""No way of adding a route to the SLM application is invisible to the registry check (#14415).

``main.py`` lists the surfaces it leaves open. ``mount`` and the websocket form
of ``add_api_route`` were not matched at all, and a bare name that held the
application by any route other than a plain module-level assignment was taken
for a different object. Both gaps were silent: the check passed. Each test here
gives an UNDECLARED surface and expects it to be seen.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _main_route_surface  # noqa: E402
from _main_route_surface import (  # noqa: E402
    _all_bypass_calls,
    _app_aliases,
    _app_mounts,
    _decorator_calls,
    _is_declared,
    _is_gated,
    _main_source,
)

_ROUTER_ON_ROUTER = "\n_outer = APIRouter()\n_outer.include_router(health_router)\n"


def _surface(source: str) -> tuple[set[str], list[str]]:
    """(names seen without a gate, calls reported as unreadable) for *source*."""
    calls, unreadable = _all_bypass_calls(ast.parse(source))
    return {name for name, call in calls.items() if not _is_gated(call)}, unreadable


@pytest.mark.parametrize(
    "call",
    [
        "app.mount('/sub', hidden)",
        "app.mount('/sub', app=hidden)",
        "app.host('sub.example', hidden)",
        "app.add_api_websocket_route('/ws', hidden)",
        "app.add_api_websocket_route('/ws', endpoint=hidden)",
        "app.add_route('/x', hidden)",
        "app.add_route('/x', route=hidden)",
        "app.add_websocket_route('/ws', hidden)",
        "other = app\nother.mount('/sub', hidden)",
    ],
)
def test_a_surface_added_by_a_call_is_seen_as_ungated(call: str) -> None:
    assert _surface(call) == ({"hidden"}, [])


@pytest.mark.parametrize("decorator", ["api_route", "route", "websocket_route"])
def test_a_surface_added_by_a_general_decorator_is_seen_as_ungated(decorator: str) -> None:
    assert _surface(f"@app.{decorator}('/x')\nasync def hidden():\n    pass\n") == ({"hidden"}, [])


def test_a_gated_websocket_route_is_not_reported() -> None:
    assert _surface("app.add_api_websocket_route('/ws', handler, dependencies=_SM)") == (set(), [])


@pytest.mark.parametrize(
    "call",
    [
        "app.mount('/sub', build())",
        "app.mount('/sub')",
        "app.mount('/sub', hidden, dependencies=_SM)",
        "app.router.mount('/sub', hidden)",
    ],
)
def test_a_mount_that_cannot_be_read_is_reported(call: str) -> None:
    """A mount takes no dependencies, so one that passes them must not read as gated."""
    seen, unreadable = _surface(call)
    assert seen == set() and unreadable


@pytest.mark.parametrize(
    "source",
    [
        "def register(target):\n    target.include_router(hidden)\nregister(app)\n",
        "if debug:\n    app2 = app\napp2.include_router(hidden)\n",
        "app2 = pick(app)\napp2.include_router(hidden)\n",
        "from elsewhere import app2\napp2.include_router(hidden)\n",
        "app2 = APIRouter()\napp2 = pick(app)\napp2.include_router(hidden)\n",
        "app2 = APIRouter()\ndef register(app2):\n    app2.include_router(hidden)\n",
        "def register(target):\n    target.mount('/sub', hidden)\n",
        "def register(target):\n    target.add_api_route('/x', hidden)\n",
        "def register(target):\n    @target.get('/x')\n    async def hidden():\n        pass\n",
    ],
)
def test_a_bare_name_that_may_hold_the_application_is_reported(source: str) -> None:
    """The decision of #14415: a name is skipped only when it is known to be another router."""
    seen, unreadable = _surface(source)
    assert seen == set() and unreadable


def test_the_routers_a_helper_mounts_are_read_with_their_gates() -> None:
    """``mount_backend_read_routers`` puts three routers on the application outside ``main.py`` (#23533)."""
    calls, unreadable = _all_bypass_calls(ast.parse(_main_source()))
    assert unreadable == []
    helped = {"services_router", "services_read_router", "roles_router"}
    assert helped <= set(calls) and all(_is_gated(calls[name]) for name in helped)


_HELPER_IMPORT = "from api.node_service_mounts import mount_backend_read_routers\n"


def _helper_source(monkeypatch, tmp_path, body: str, parameters: str = "target, gate") -> None:
    (tmp_path / "api").mkdir()
    helper = f"def mount_backend_read_routers({parameters}):\n    {body}\n"
    (tmp_path / "api" / "node_service_mounts.py").write_text(helper, encoding="utf-8")
    monkeypatch.setattr(_main_route_surface, "_BACKEND_ROOT", tmp_path)


def test_an_ungated_router_added_inside_a_helper_is_seen(monkeypatch, tmp_path) -> None:
    _helper_source(monkeypatch, tmp_path, "target.include_router(hidden)")
    assert _surface(_HELPER_IMPORT + "mount_backend_read_routers(app, _SM)\n") == ({"hidden"}, [])


@pytest.mark.parametrize(
    ("parameters", "call"),
    [
        ("target, gate=()", "app"),
        ("target, gate=()", "app, _SM"),
        ("target, *gate", "app"),
        ("target, *, gate=()", "app"),
        ("target, **gate", "app"),
        ("target, gate", "app, *_SM"),
        ("target, gate", "app, gate=_SM"),
    ],
)
def test_a_helper_whose_gate_may_be_left_out_is_reported(monkeypatch, tmp_path, parameters: str, call: str) -> None:
    """The body says ``dependencies=gate``, and the call does not show that the gate is empty."""
    _helper_source(monkeypatch, tmp_path, "target.include_router(hidden, dependencies=gate)", parameters)
    seen, unreadable = _surface(_HELPER_IMPORT + f"mount_backend_read_routers({call})\n")
    assert seen == set() and len(unreadable) == 1


def test_a_helper_whose_gate_is_filled_by_position_is_read(monkeypatch, tmp_path) -> None:
    _helper_source(monkeypatch, tmp_path, "target.include_router(hidden, dependencies=gate)")
    assert _surface(_HELPER_IMPORT + "mount_backend_read_routers(app, _SM)\n") == (set(), [])


def test_a_route_added_through_a_second_name_inside_a_helper_is_reported(monkeypatch, tmp_path) -> None:
    _helper_source(monkeypatch, tmp_path, "other = target; add = other.include_router; add(hidden)")
    assert _surface(_HELPER_IMPORT + "mount_backend_read_routers(app, _SM)\n")[1]


@pytest.mark.parametrize(
    "body",
    [
        "target.mount('/extra', health_router)",
        "target.add_api_route('/extra', health_router)",
        "exec('')\n    @target.get('/extra')\n    def health_router(): pass",
    ],
)
def test_a_helpers_route_named_after_a_router_is_reported(monkeypatch, tmp_path, body: str) -> None:
    """The registry line of the router must not cover another surface that has its name."""
    _helper_source(monkeypatch, tmp_path, body)
    source = _HELPER_IMPORT + "app.include_router(health_router)\nmount_backend_read_routers(app, _SM)\n"
    assert any("registered as both" in problem for problem in _surface(source)[1])


def test_a_helper_that_passes_the_application_on_is_reported(monkeypatch, tmp_path) -> None:
    _helper_source(monkeypatch, tmp_path, "elsewhere(target)")
    seen, unreadable = _surface(_HELPER_IMPORT + "mount_backend_read_routers(app, _SM)\n")
    assert seen == set() and len(unreadable) == 1


@pytest.mark.parametrize(
    "source",
    [
        "from elsewhere import register\nregister(app)\n",
        "registry.register(app)\n",
        "from elsewhere import register\nregister(target=app)\n",
        "other = app\nregister(other)\n",
        _HELPER_IMPORT + "mount_backend_read_routers(app, [], _SM)\n",
        "app.get('/x')(hidden)\n",
        "app.websocket('/ws')(hidden)\n",
        "add = app.include_router\nadd(hidden)\n",
        "add = other.include_router\nadd(hidden)\n",
        "add = other.add_api_route\nadd('/x', hidden)\n",
        "add = other.get\nadd('/x')(hidden)\n",
        "add = holder.app.include_router\nadd(hidden)\n",
        "app.routes.append(hidden)\n",
        "app.router.routes.append(hidden)\n",
        "def register(target):\n    elsewhere(target)\nregister(app)\n",
    ],
)
def test_another_way_to_the_application_is_reported(source: str) -> None:
    assert _surface(source)[1], f"not reported: {source}"


@pytest.mark.parametrize(
    "source",
    [
        "def APIRouter():\n    return app\nsub = APIRouter()\nsub.include_router(hidden)\n",
        "sub = APIRouter()\nmatch app:\n    case sub:\n        sub.mount('/x', hidden)\n",
    ],
)
def test_a_router_name_that_is_bound_again_is_not_trusted(source: str) -> None:
    assert _surface(source)[1], f"not reported: {source}"


def test_a_method_kept_from_a_router_built_here_is_not_reported() -> None:
    assert _surface("sub = APIRouter()\nadd = sub.include_router\nadd(hidden)\n") == (set(), [])


def test_a_name_inside_another_lines_reason_is_not_declared() -> None:
    declared = '#   root (@app.get("/metrics")) — the metrics banner\n#       metrics for the scraper\n'
    assert _is_declared("root", declared)
    assert not _is_declared("metrics", declared)


def test_a_router_on_router_include_beside_the_real_main_still_passes() -> None:
    before = _surface(_main_source())
    assert before[0] and before[1] == [], "main.py itself must be readable"
    assert _surface(_main_source() + _ROUTER_ON_ROUTER) == before


def test_an_undeclared_mount_beside_the_real_main_is_seen() -> None:
    seen, unreadable = _surface(_main_source() + "\napp.mount('/sub', hidden)\n")
    assert "hidden" in seen and unreadable == []


# Moved from test_prometheus_scrape_is_unauthenticated_14339.py with the parser they test.


def test_an_alias_of_app_is_resolved_before_receiver_matching():
    """The concrete exploit demonstrated in #14366.

    ``application = app`` followed by ``application.include_router(...)``
    used to read as a receiver that is not literally named ``app`` and was
    skipped exactly like a genuinely different router object — leaving a
    mounted, ungated, undeclared router unreachable by this check.
    """
    tree = ast.parse("application = app\napplication.include_router(some_router, prefix='/x')\n")
    aliases = _app_aliases(tree)
    assert "application" in aliases, "a direct alias of app was not resolved"

    calls, unparseable = _app_mounts(tree)
    assert not unparseable
    assert "some_router" in calls, "a router mounted through an alias of app was not caught"


def test_an_alias_extends_transitively_within_the_module():
    """`y = x` after `x = app` is still a module-level alias of `app`.

    Bounded to a single forward pass over `tree.body`, matching what
    `_app_aliases` documents: only names that resolve back to `app` through
    other module-level assignments are treated as aliases.
    """
    tree = ast.parse("x = app\ny = x\ny.include_router(some_router)\n")
    aliases = _app_aliases(tree)
    assert {"x", "y"} <= aliases

    calls, unparseable = _app_mounts(tree)
    assert not unparseable
    assert "some_router" in calls


def test_a_name_that_is_never_assigned_from_app_is_not_treated_as_an_alias():
    """The alias resolution must not swallow ordinary router-on-router includes.

    `sub_router` is built here as a router of its own, so it must still read as
    a legitimately different object, not a bypass.
    """
    tree = ast.parse("sub_router = APIRouter()\nsub_router.include_router(x)\n")
    aliases = _app_aliases(tree)
    assert "sub_router" not in aliases

    calls, unparseable = _app_mounts(tree)
    assert not calls
    assert not unparseable


def test_a_decorator_reached_through_an_ambiguous_receiver_fails_closed():
    """`@app.router.get(...)` reaches the app just as directly as
    `app.router.include_router(...)` already does. It must be reported as
    unreadable, never silently skipped as "some other object's decorator".
    """
    tree = ast.parse("@app.router.get('/api/sneaky3')\nasync def sneaky3():\n    return {}\n")
    calls, unparseable = _decorator_calls(tree, frozenset())
    assert not calls, "an ambiguous receiver must not be classified as a clean mount"
    assert unparseable, "an ambiguous receiver was silently skipped instead of failing closed"
