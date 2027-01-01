# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Stand-ins for the parts of an aiohttp response that tests read (#24260)."""

from __future__ import annotations

from types import SimpleNamespace


def streamed_content(*pieces: bytes, asked: list[bytes] | None = None) -> SimpleNamespace:
    """A ``response.content`` that hands the body over in *pieces*, as a real one does.

    *asked*, when given, receives each piece as it is taken.
    """

    async def _iter_chunked(_size):
        for piece in pieces:
            if asked is not None:
                asked.append(piece)
            yield piece

    return SimpleNamespace(iter_chunked=_iter_chunked)
