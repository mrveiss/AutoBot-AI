# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The name the SLM shows for a node, as the host variable every inventory producer stamps (#24628)."""

from typing import Any

# Ansible templates inventory values, so a name holding one of these is not passed on.
_TEMPLATE_MARKERS = ("{{", "{%", "{#")


def node_name_vars(node: Any) -> dict[str, str]:
    """``{"node_hostname": <name>}`` for *node*, or ``{}``: the reader then uses the inventory host name.

    Control characters are left out: the name becomes a label in a configuration file.
    """
    name = getattr(node, "hostname", None)
    shown = "".join(char for char in name if char.isprintable()).strip() if isinstance(name, str) else ""
    if not shown or any(marker in shown for marker in _TEMPLATE_MARKERS):
        return {}
    return {"node_hostname": shown}
