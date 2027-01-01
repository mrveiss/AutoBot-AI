# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Start log forwarding with the backend, only where an administrator set it up (#553, #24407).

Logs leave this host, so both have to be true: an administrator switched auto-start on, and at least one enabled
destination says where to send (an address, or a file).
"""

from __future__ import annotations

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


async def start_configured_forwarder() -> bool:
    """True when forwarding was started in this worker process."""
    from api.log_forwarding import _get_forwarder

    forwarder = await _get_forwarder()
    if not forwarder.auto_start:
        logger.info("Log forwarding: auto-start is off")
        return False
    if not await forwarder.start():
        return False
    logger.info("Log forwarding: started")
    return True
