# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Reading a robots.txt answer, up to one shared limit (#24260)."""

from __future__ import annotations

from typing import Any

from autobot_shared.env_utils import env_registered
from autobot_shared.http_body import read_limited

#: Bytes of a robots.txt that are parsed. RFC 9309 asks for at least 500 KiB, so the registered range starts there.
ROBOTS_MAX_BYTES: int = env_registered("AUTOBOT_ROBOTS_MAX_BYTES")


async def read_robots_text(response: Any) -> str:
    """The robots.txt in *response* as text; a longer file is parsed up to the last whole line within the limit.

    A longer file with no line end at all reads as empty, which allows everything: there is no whole rule in it,
    and a robots.txt that cannot be read allows too.
    """
    body, longer = await read_limited(response, ROBOTS_MAX_BYTES)
    if longer:
        # "\r" ends a line too. A rule cut in half could block far more than it says.
        body = body[: max(body.rfind(b"\n"), body.rfind(b"\r")) + 1]
    return body.decode("utf-8", errors="replace")
