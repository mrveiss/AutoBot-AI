# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Reading an outbound answer up to a size limit, in one place (#24260).

One ``response.content.read(limit)`` returns what has arrived so far, not the whole body up to the
limit, so an answer that arrives in several pieces is cut short and nothing says so.
"""

from __future__ import annotations

from typing import Any

_PIECE_BYTES = 65536


async def read_limited(response: Any, max_bytes: int) -> tuple[bytes, bool]:
    """``(body, longer)``: the first *max_bytes* of the aiohttp *response* body, and whether there was more.

    The body is read in pieces to its end or until it passes the limit; no later piece is asked for.
    Whether a longer body is refused or shortened is the caller's choice.
    """
    body = bytearray()
    async for piece in response.content.iter_chunked(_PIECE_BYTES):
        body += piece
        if len(body) > max_bytes:
            return bytes(body[:max_bytes]), True
    return bytes(body), False
