# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Whether the installation's one VNC desktop can be viewed in a browser (#22146, #22211).

There is one desktop, on the fleet node with the ``vnc`` role, and only that role installs the browser client
(noVNC). Advanced Control used to look for the client's directory on the machine the backend runs on, which
is another machine: it said "not available" about a desktop it had never asked for.
"""

from fastapi import HTTPException, status

from api.vnc_proxy import probe_vnc_status
from services.vnc_observations import DESKTOP_VNC
from type_defs.common import Metadata


async def desktop_page_available() -> bool | None:
    """True when the desktop node serves its noVNC page, False when it does not or no such node is registered.

    None when the fleet's registry could not be read: nothing is known about the desktop then.
    """
    try:
        return bool((await probe_vnc_status(DESKTOP_VNC))["accessible"])
    except HTTPException as exc:
        return False if exc.status_code == status.HTTP_404_NOT_FOUND else None


async def with_desktop_page(capabilities: Metadata) -> Metadata:
    """The session launcher's *capabilities*, with the desktop node's answer for what can be viewed."""
    return {**capabilities, "novnc_available": await desktop_page_available()}
