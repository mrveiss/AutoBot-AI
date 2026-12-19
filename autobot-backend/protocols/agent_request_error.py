# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The outcome of a peer request whose handler failed (#23270)."""

from typing import Any


class AgentRequestError(RuntimeError):
    """The recipient received a request and its handler answered with an ERROR message.

    Distinct from a request that got no answer: ``send_agent_request`` returns ``None`` for a
    timeout or an unreachable peer, and raises this for a peer that answered "I failed".
    ``detail`` is the error reply's payload content (the peer's ``error`` / ``error_type``).
    """

    def __init__(self, recipient_id: str, detail: Any) -> None:
        super().__init__(f"agent {recipient_id!r} failed the request: {detail}")
        self.recipient_id = recipient_id
        self.detail = detail
