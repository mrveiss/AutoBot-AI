# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which node holds the fleet's Redis, for the updater's inventory (#24030).

The rule is the setup wizard's: the node whose DECLARED role is ``redis``. Without one it is the node with
``slm-database``, whose groups run Redis too. Several candidates are a problem to report, never a guess.

The variable is deliberately not ``redis_host``: other settings, the user database's address among them,
default to that name and would move with it. Only ``_shared/tasks/keep_redis_address.yml`` reads these.
"""

from __future__ import annotations

import ipaddress
from typing import Any

#: In order: the first role that any node declares decides.
_REDIS_ROLES = ("redis", "slm-database")


def _is_loopback(address: str) -> bool:
    try:
        return ipaddress.ip_address(address).is_loopback
    except ValueError:  # a host name
        return address == "localhost"


def _holders(nodes: list[Any]) -> list[Any]:
    for role in _REDIS_ROLES:
        found = [node for node in nodes if role in {str(name).strip().lower() for name in node.roles or []}]
        if found:
            return found
    return []


def fleet_redis_vars(nodes: list[Any]) -> dict[str, str]:
    """The Redis node's inventory name, the address other nodes reach it at, and what is wrong, if anything."""
    holders = _holders(nodes)
    if not holders:
        problem = "no node has the role redis"
    elif len(holders) > 1:
        problem = "several nodes hold Redis: " + ", ".join(sorted(str(node.node_id) for node in holders))
    else:
        address = str(holders[0].ip_address or "").strip()
        usable = bool(address) and not _is_loopback(address)
        lost = "" if usable or len(nodes) == 1 else "the Redis node is registered without an address others can use"
        return {
            "fleet_redis_node": holders[0].node_id,
            "fleet_redis_host": address if usable else "",
            "fleet_redis_problem": lost,
        }
    return {"fleet_redis_node": "", "fleet_redis_host": "", "fleet_redis_problem": problem}
