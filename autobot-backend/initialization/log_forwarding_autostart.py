# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Start log forwarding with the backend, only where an administrator set it up (#553, #24407).

Logs leave this host, so all of it has to be true: the forwarder is installed, an administrator switched
auto-start on, and at least one enabled destination says where to send (an address, or a file).
"""

from __future__ import annotations

import threading

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


async def start_configured_forwarder() -> bool:
    """True when forwarding was started."""
    from api.log_forwarding import LogForwarder, _get_forwarder

    if not LogForwarder:
        logger.info("Log forwarding: the forwarder is not installed here, not started")
        return False
    forwarder = await _get_forwarder()
    if not forwarder.auto_start:
        logger.info("Log forwarding: auto-start is off")
        return False
    configured = (destination.config for destination in forwarder.destinations.values())
    if not any(config.enabled and (config.url or config.file_path) for config in configured):
        logger.info("Log forwarding: auto-start is on but no enabled destination has an address")
        return False
    # ``start`` stays in its own loop until ``stop``: on the event loop it would never return.
    threading.Thread(target=forwarder.start, name="log-forwarding", daemon=True).start()
    logger.info("Log forwarding: started")
    return True
