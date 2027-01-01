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
import os
import sys

from autobot_shared.stream_logging import route_console_to_stderr

# Stdout is the protocol. Before any import that can log: the protocol keeps a private handle to it, and file
# descriptor 1 (console logs, a stray print, a library's own handler) points at stderr. As the MCP worker does.
_protocol_out = None
if __name__ == "__main__":
    route_console_to_stderr()
    _protocol_out = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)

from acp.runner import autobot_turn_runner  # noqa: E402
from acp.server import AcpServer  # noqa: E402
from acp.transport import AcpStdioTransport  # noqa: E402
from autobot_shared.logging_manager import get_logger, setup_logging  # noqa: E402

logger = get_logger(__name__)


async def _main() -> int:
    server = AcpServer(runner=autobot_turn_runner, transport=AcpStdioTransport(_protocol_out))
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
