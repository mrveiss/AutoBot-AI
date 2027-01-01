# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Give every worker process its log forwarding supervisor (#553, #24407, #24415).

The supervisor follows the saved settings: after a start of the service it forwards only when an administrator
switched auto-start on and an enabled destination says where to send; a restart of one worker changes nothing.
"""

from __future__ import annotations

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


async def start_configured_forwarder() -> bool:
    """True when this worker process forwards from the start."""
    from api.log_forwarding import _get_forwarder

    forwarder = await _get_forwarder()
    forwarder.supervise()
    await forwarder.tick()
    if forwarder.running:
        logger.info("Log forwarding: started")
    return forwarder.running
