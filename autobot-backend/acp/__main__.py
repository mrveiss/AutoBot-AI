# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
ACP agent entry point (#14825).

Run as an ACP agent from any compatible client:

    python -m acp

The client spawns this as a sub-process and speaks JSON-RPC 2.0 over stdio.
Nothing may write to stdout except protocol traffic — logging goes to stderr.
"""

import asyncio
import sys

from autobot_shared.stream_logging import route_console_to_stderr

if __name__ == "__main__":
    route_console_to_stderr()  # stdout is the protocol: before any import below builds a log handler

from acp.runner import autobot_turn_runner  # noqa: E402
from acp.server import AcpServer  # noqa: E402
from autobot_shared.logging_manager import get_logger, setup_logging  # noqa: E402

logger = get_logger(__name__)


async def _main() -> int:
    server = AcpServer(runner=autobot_turn_runner)
    logger.info("AutoBot ACP agent starting on stdio")
    try:
        await server.run()
    except KeyboardInterrupt:
        logger.info("AutoBot ACP agent interrupted")
    logger.info("AutoBot ACP agent stopped")
    return 0


if __name__ == "__main__":
    setup_logging()  # script startup: file logging on (#20894)
    sys.exit(asyncio.run(_main()))
