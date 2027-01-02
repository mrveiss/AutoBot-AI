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
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from autobot_shared.role_group_ownership import merge_declared_roles
from config import settings
from services.inventory_builder import _strip_undeclared_privileged_groups, groups_for_role_tokens
from services.inventory_node_name import node_name_vars
from services.role_removal_dir import detected_roles_if_fresh
from services.temp_inventory import single_host_inventory

DEPLOY_PLAYBOOK = "deploy.yml"


def _has_reported(node: Any) -> bool:
    """Whether the node's agent told recently which roles run there.

    The declared roles prove nothing about the rest: every node keeps ``slm-agent`` there. Neither does an empty
    report, nor an old one (``role_removal_dir``).
    """
    if not node.detected_roles:
        return False
    timeout = settings.heartbeat_interval * settings.unhealthy_threshold
    now = datetime.now(timezone.utc)
    return detected_roles_if_fresh(node, now, timeout, node.detected_roles[0]) is not None


def _host_facts(node: Any, deploying: list[str], removal_only: bool) -> tuple[dict[str, Any], set[str]]:
    """The host variables and groups the ``role_*_active`` facts read, for *node* once *deploying* is on it.

    A detected role counts as declared only where the facts decide nothing but removal (*removal_only*). Where they
    also decide what is deployed, it must not (#14560), and variables and groups are those of the fleet inventory.

    ``host_roles_known`` tells ``clean_wrong_node_dir.yml`` whether a false fact says anything about this host. It
    does not where detected roles are held back from the facts.
    """
    declared = merge_declared_roles(node.roles, deploying)
    detected = list(node.detected_roles or [])
    running = merge_declared_roles(declared, detected)
    groups = groups_for_role_tokens(declared, detected)
    if not removal_only:
        groups = _strip_undeclared_privileged_groups(SimpleNamespace(roles=declared), groups)
    hostvars = {
        **node_name_vars(node),
        "node_roles": running,
        "node_roles_declared": running if removal_only else declared,
        "host_roles_known": removal_only and _has_reported(node),
    }
    return hostvars, groups


def role_deploy_inventory(
    node: Any, deploying: list[str], ansible_dir: Path, playbook: str = DEPLOY_PLAYBOOK
) -> AbstractAsyncContextManager[Path]:
    """The inventory file for deploying *deploying* to *node*; removed when the ``async with`` block ends.

    Only ``deploy.yml`` takes its roles from the command, so the facts decide only removal there. Another *playbook*,
    such as ``provision-fleet-roles.yml``, may deploy by them.
    """
    hostvars, groups = _host_facts(node, deploying, removal_only=playbook == DEPLOY_PLAYBOOK)
    return single_host_inventory(node.ip_address, hostvars, groups, ansible_dir)
