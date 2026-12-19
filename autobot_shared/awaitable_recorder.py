# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A test double for the graph's awaitable ``stream_callback`` (#23269).

The graph awaits every message it streams, so a recording callback must be a coroutine function; a bare
``list.append`` would hand ``await`` a ``None``.
"""

from typing import Any, Awaitable, Callable, List


def awaiting(sink: List[Any]) -> Callable[[Any], Awaitable[None]]:
    """An awaitable callback that appends each message it is given to *sink*."""

    async def record(message: Any) -> None:
        sink.append(message)

    return record
