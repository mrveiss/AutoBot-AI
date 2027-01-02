# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Agent Client Protocol (ACP) server surface for AutoBot (#14825)."""

from acp.protocol import ACP_PROTOCOL_VERSION, AcpError, AcpMethod

__all__ = ["AcpServer", "AcpError", "AcpMethod", "ACP_PROTOCOL_VERSION"]


def __getattr__(name: str) -> object:
    """``AcpServer`` on first use (#17629).

    ``python -m acp`` runs this file before ``__main__`` can take stdout for the protocol, and importing
    the server builds its loggers, which may write a line there.
    """
    if name == "AcpServer":
        from acp.server import AcpServer

        return AcpServer
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
