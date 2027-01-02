# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every inventory producer stamps the name the SLM shows (#24628)."""

from types import SimpleNamespace

import pytest

from services.inventory_builder import build_registry_inventory
from services.inventory_node_name import node_name_vars


def _node(**fields) -> SimpleNamespace:
    base = {"node_id": "n1", "ip_address": "node.example.test", "ssh_user": "svc", "ssh_port": 22}
    return SimpleNamespace(**{**base, "roles": ["backend"], "detected_roles": [], **fields})


def test_the_fleet_inventory_carries_the_name() -> None:
    inventory = build_registry_inventory([_node(hostname="Desk one")], local_ip_check=lambda ip: False)
    assert inventory["all"]["hosts"]["n1"]["node_hostname"] == "Desk one"


@pytest.mark.parametrize("hostname", [None, "", " \n", "{{ x }}", "{\n{ x }}", "a{% y %}", "{# z"])
def test_no_name_or_a_name_ansible_would_template_is_left_out(hostname) -> None:
    assert node_name_vars(_node(hostname=hostname)) == {}
    assert node_name_vars(_node()) == {}


def test_a_control_character_is_left_out_of_the_name() -> None:
    assert node_name_vars(_node(hostname="Desk\n\x7f one\x85")) == {"node_hostname": "Desk one"}
