# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The inventory of a role deployment: one host, and what is known to run on it (#15348, #24073).

The ``role_*_active`` facts in ``group_vars/all.yml`` read a host's roles and groups. A run that names
only the host makes every one of them false, and "false" is what the roles' clean-up tasks take as
"this component does not belong here": they then remove the other components' directories from a host
that runs several. So a deployment states the host's roles, not only the ones it deploys, and says so
when it knows none.
"""

from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Any

from autobot_shared.role_group_ownership import merge_declared_roles
from services.inventory_builder import groups_for_role_tokens
from services.temp_inventory import single_host_inventory


def _host_facts(node: Any, deploying: list[str]) -> tuple[dict[str, Any], set[str]]:
    """The host variables and groups the ``role_*_active`` facts read, for *node* once *deploying* is on it.

    ``node_roles_declared`` is left out on purpose. The fleet inventory sets it so that a role which is only
    detected deploys nothing (#14560). Here the caller names what is deployed, and the facts decide what is
    removed, so a detected role must count: without that variable the facts read ``node_roles``.

    An empty list means "nothing reported yet", not "runs nothing" (``role_removal_dir``). ``host_roles_known``
    then tells ``clean_wrong_node_dir.yml`` that a false fact says nothing about this host.
    """
    declared = merge_declared_roles(node.roles, deploying)
    detected = list(node.detected_roles or [])
    hostvars = {
        "node_roles": merge_declared_roles(declared, detected),
        "host_roles_known": bool(node.roles or detected),
    }
    return hostvars, groups_for_role_tokens(declared, detected)


def role_deploy_inventory(node: Any, deploying: list[str], ansible_dir: Path) -> AbstractAsyncContextManager[Path]:
    """The inventory file for deploying *deploying* to *node*; removed when the ``async with`` block ends."""
    hostvars, groups = _host_facts(node, deploying)
    return single_host_inventory(node.ip_address, hostvars, groups, ansible_dir)
