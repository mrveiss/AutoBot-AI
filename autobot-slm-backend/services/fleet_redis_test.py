# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24030: the updater's inventory names the node that holds the fleet's Redis, by the install's rule."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from services.fleet_redis import fleet_redis_vars
from services.inventory_builder import build_registry_inventory


def _node(name: str, roles: list, address: str | None = None, detected: list | None = None) -> SimpleNamespace:
    address = f"{name}.example.test" if address is None else address
    return SimpleNamespace(
        node_id=name, ip_address=address, roles=roles, detected_roles=detected or [], ssh_user=None, ssh_port=None
    )


_SLM = _node("slm", ["slm-backend", "slm-database"])


@pytest.mark.parametrize(
    "nodes, holder, address",
    [
        ([_SLM, _node("db", ["redis"]), _node("pg", ["postgres"])], "db", "db.example.test"),
        ([_SLM, _node("app", ["backend"])], "slm", "slm.example.test"),
        ([_node("slm", ["slm-database"], "127.0.0.1")], "slm", ""),
        ([_SLM, _node("app", ["backend"], detected=["redis"])], "slm", "slm.example.test"),
    ],
    ids=["a-node-with-the-role-wins", "else-slm-database", "one-machine-by-loopback", "detected-does-not-count"],
)
def test_the_node_with_the_role_wins_and_slm_database_is_the_fallback(nodes, holder, address) -> None:
    assert fleet_redis_vars(nodes) == {
        "fleet_redis_node": holder,
        "fleet_redis_host": address,
        "fleet_redis_problem": "",
    }


@pytest.mark.parametrize(
    "nodes, said",
    [
        ([_node("app", ["backend"])], "no node"),
        ([_SLM, _node("b", ["redis"]), _node("a", ["redis"])], "several nodes hold Redis: a, b"),
    ],
)
def test_none_or_several_name_no_node_and_say_why(nodes, said) -> None:
    found = fleet_redis_vars(nodes)
    assert (found["fleet_redis_node"], found["fleet_redis_host"]) == ("", "")
    assert said in found["fleet_redis_problem"]


@pytest.mark.parametrize("address", ["127.0.0.1", "localhost", ""])
def test_an_address_other_nodes_cannot_use_is_a_problem_not_an_address(address) -> None:
    found = fleet_redis_vars([_node("slm", ["slm-database"], address), _node("app", ["backend"])])
    assert (found["fleet_redis_node"], found["fleet_redis_host"]) == ("slm", "")
    assert found["fleet_redis_problem"]


def test_the_updaters_inventory_carries_it_and_leaves_the_shared_name_alone() -> None:
    """``redis_host`` also moves the user database's address (roles/postgresql), so it must stay unset."""
    names = build_registry_inventory([_SLM, _node("db", ["redis"])], lambda _ip: False)["all"]["vars"]
    assert (names["fleet_redis_node"], names["fleet_redis_host"]) == ("db", "db.example.test")
    assert "redis_host" not in names and "slm_autobot_users_host" not in names
