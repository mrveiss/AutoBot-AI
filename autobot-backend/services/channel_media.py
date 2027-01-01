# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Reading a messaging channel's media download under a byte cap (#23107)."""

from __future__ import annotations

from typing import Any, Optional

_CHUNK_BYTES = 64 * 1024


class MediaTooLarge(Exception):
    """A channel's media is larger than the caller takes; the rest of it was not read."""


async def read_body(response: Any, max_bytes: Optional[int]) -> bytes:
    """The body of *response*; :class:`MediaTooLarge` once it passes *max_bytes*. None reads it whole."""
    if max_bytes is None:
        return await response.read()
    chunks: list[bytes] = []
    total = 0
    async for chunk in response.content.iter_chunked(_CHUNK_BYTES):
        total += len(chunk)
        if total > max_bytes:
            raise MediaTooLarge()
        chunks.append(chunk)
    return b"".join(chunks)
