# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A fake ``socket.getaddrinfo`` faithful to the real one, for tests of the SSRF guards (#17827).

An IP literal answers as itself (so a loopback or metadata literal is really refused by the pin), a name answers
from the ``names`` map, and any other name answers ``default`` (a public address).

Patch it over ``socket.getaddrinfo`` (the module the guard reaches through ``loop.getaddrinfo`` in
``autobot_shared.url_safety``): the patch is process-global for the duration of the test.
"""

import ipaddress
from typing import Callable

PUBLIC_ADDRESS = "93.184.216.34"


def fake_getaddrinfo(names: dict[str, str] | None = None, default: str = PUBLIC_ADDRESS) -> Callable:
    """Build a ``getaddrinfo`` replacement: literal -> itself, known name -> ``names[name]``, else ``default``."""
    table = names or {}

    def _getaddrinfo(host, port, *args, **kwargs):
        try:
            ipaddress.ip_address(host)
            answer = host
        except ValueError:
            answer = table.get(host, default)
        return [(2, 1, 6, "", (answer, 0))]

    return _getaddrinfo
