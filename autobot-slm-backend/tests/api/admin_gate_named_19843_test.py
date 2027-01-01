# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every gated router of the SLM is gated by the admin check, not by just any dependency (#19843).

``main.py`` lists the routers it leaves open, and ``test_prometheus_scrape_is_unauthenticated_14339`` holds every other
one to having a ``dependencies=`` argument. That argument could name anything: a rate limit gates nobody. Here it has
to be one of the two gates that ``test_slm_gate_admin_only_20631`` proves admit an administrator, or, for the second,
the machine agent key; and which routers take that key is a list.
"""

from __future__ import annotations

import ast
import sys
from collections import defaultdict
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _main_route_surface import (  # noqa: E402
    _all_bypass_calls,
    _app_aliases,
    _imported_function,
    _is_app_receiver,
    _is_gated,
    _main_tree,
    _takes_exactly,
)

_ADMIN = "_SM"
_ADMIN_OR_AGENT = "_SM_OR_AGENT"
#: Routers a node's agent calls with the machine key; everything else answers administrators only.
_AGENT_KEY_ROUTERS = {
    "code_sync_router",
    "events_router",
    "node_ssh_password_internal_router",
    "nodes_router",
    "roles_router",
    "secrets_backup_status_router",
    "services_read_router",
}


def _handed_values(tree: ast.Module) -> dict[str, set[str]]:
    """``{parameter: names main.py passes for it}`` of the functions that mount routers for ``main.py``."""
    values: dict[str, set[str]] = defaultdict(set)
    aliases = _app_aliases(tree)
    for call in ast.walk(tree):
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.args):
            continue
        helper = _imported_function(tree, call.func.id) if _is_app_receiver(call.args[0], aliases) else None
        if helper is not None and _takes_exactly(helper, call):
            for parameter, value in zip(helper.args.args, call.args):
                values[parameter.arg].add(ast.unparse(value))
    return values


def _gate_names(call: ast.AST, handed: dict[str, set[str]]) -> set[str]:
    """What ``dependencies=`` of *call* names: ``_SM``, ``list(gate)``, or the source text of any other shape."""
    value = next(kw.value for kw in call.keywords if kw.arg == "dependencies")
    if isinstance(value, ast.Call) and ast.unparse(value.func) == "list" and len(value.args) == 1:
        value = value.args[0]
    written = ast.unparse(value)
    return handed.get(written, {written})


def _mounts_by_a_helper(tree: ast.Module) -> list[ast.Call]:
    """The ``include_router`` calls inside the functions ``main.py`` hands the application to."""
    aliases = _app_aliases(tree)
    found = []
    for call in ast.walk(tree):
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.args):
            continue
        helper = _imported_function(tree, call.func.id) if _is_app_receiver(call.args[0], aliases) else None
        if helper is not None and _takes_exactly(helper, call):
            inside = (node for statement in helper.body for node in ast.walk(statement))
            found += [node for node in inside if isinstance(node, ast.Call)]
    return found


def _gates(tree: ast.Module) -> dict[str, set[str]]:
    """``{router: every gate of every registration of it}``; the collected map keeps one registration per name."""
    calls, unreadable = _all_bypass_calls(tree)
    assert not unreadable, unreadable
    handed = _handed_values(tree)
    found: dict[str, set[str]] = defaultdict(set)
    mounts = [node for node in [*ast.walk(tree), *_mounts_by_a_helper(tree)] if isinstance(node, ast.Call)]
    again = [(ast.unparse(n.args[0]), n) for n in mounts if getattr(n.func, "attr", "") == "include_router" and n.args]
    for name, call in [*calls.items(), *again]:
        if name in calls and _is_gated(call):
            found[name] |= _gate_names(call, handed)
    return dict(found)


def _not_admin(tree: ast.Module) -> dict[str, set[str]]:
    return {name: gates for name, gates in _gates(tree).items() if not gates <= {_ADMIN, _ADMIN_OR_AGENT}}


def test_every_gated_router_takes_the_admin_gate() -> None:
    wrong = _not_admin(_main_tree())
    assert not wrong, f"mount these with dependencies={_ADMIN}: {wrong}"


def test_only_the_listed_routers_take_the_agent_key() -> None:
    """Exact both ways; the routers mounted by ``mount_backend_read_routers`` are among them."""
    keyed = {name for name, gates in _gates(_main_tree()).items() if _ADMIN_OR_AGENT in gates}
    assert keyed == _AGENT_KEY_ROUTERS


@pytest.mark.parametrize("gate", ["[Depends(rate_limit)]", "_OTHER", "list(_OTHER)", "_SM if strict else _OTHER"])
def test_a_router_behind_some_other_dependency_is_reported(gate: str) -> None:
    source = f"app.include_router(good_router, dependencies=_SM)\napp.include_router(new_router, dependencies={gate})"
    assert set(_not_admin(ast.parse(source))) == {"new_router"}


def test_a_second_mount_behind_another_dependency_is_reported() -> None:
    """The collected map keeps the first of two gated mounts of one router; the second must not pass unread."""
    source = (
        "app.include_router(a_router, dependencies=_SM)\n"
        "app.include_router(a_router, prefix='/again', dependencies=[Depends(rate_limit)])"
    )
    assert set(_not_admin(ast.parse(source))) == {"a_router"}


def test_a_gate_handed_to_a_mounting_function_is_followed() -> None:
    """The same function, given the admin gates and given something else."""
    mount = "from api.node_service_mounts import mount_backend_read_routers\nmount_backend_read_routers(app, {}, {})"
    assert _not_admin(ast.parse(mount.format("_SM", "_SM_OR_AGENT"))) == {}
    assert set(_not_admin(ast.parse(mount.format("_OTHER", "_SM_OR_AGENT")))) == {"services_router"}
