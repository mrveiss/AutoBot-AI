# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Whether a request that failed may still have done its work: the one judgement (#22474, #23752).

Used where a tool call is sent and repeating it could do its work twice: the MCP dispatcher's in-process bridge
requests and the MCP client's calls to a server.
"""

from json import JSONDecodeError

import aiohttp

_GATEWAY_TIMEOUT = 504
_LOST = (
    TimeoutError,
    ConnectionError,  # reset or broken pipe, and a connection this side gave up
    EOFError,  # the stream closed where a reply was due
    aiohttp.ClientConnectionError,
    aiohttp.ClientPayloadError,
    # a reply that cannot be read
    aiohttp.ContentTypeError,
    JSONDecodeError,
    UnicodeDecodeError,
)


def lost_after_sending(exc: BaseException) -> bool:
    """Whether *exc* leaves open that the other side ran the request: it may have been sent."""
    if isinstance(exc, (aiohttp.ClientConnectorError, aiohttp.ConnectionTimeoutError)):
        return False  # no connection was made
    if isinstance(exc, aiohttp.ClientResponseError) and exc.status == _GATEWAY_TIMEOUT:
        return True  # something in between gave up on the answer
    return isinstance(exc, _LOST)
